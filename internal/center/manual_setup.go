package center

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"embed"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

//go:embed assets/manual
var manualAssets embed.FS

//go:embed assets/manual-launcher.sh
var manualLauncher string

//go:embed assets/manual-cli.sh
var manualCLI string

const e610ArchiveRoot = "E610-MultiOS-6.4.5-r4"
const e610ArchiveName = e610ArchiveRoot + ".tar.gz"
const e610ArchiveSHA = "35cfb7ef582d95e8f005220b518aa2a7a1acc44aac95d65c94acfbd65055f1af"
const e610ArchiveMaxSize = 64 << 20

func manualSetupFiles(driverArchive []byte) (map[string][]byte, error) {
	files := map[string][]byte{}
	err := fs.WalkDir(manualAssets, "assets/manual", func(name string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		content, err := manualAssets.ReadFile(name)
		files[strings.TrimPrefix(name, "assets/manual/")] = bytes.ReplaceAll(content, []byte("\r\n"), []byte("\n"))
		return err
	})
	if err != nil {
		return nil, err
	}
	policy, err := render("linux-update-policy.sh", renderData{KernelPackages: kernelPackagePatterns()})
	if err != nil {
		return nil, err
	}
	files["linux-update-policy.sh"] = []byte(policy)
	files["safe-server-init.sh"] = []byte(serverInit)
	files["VERSION"] = []byte(Version + "\n")
	files["software-client.json"] = []byte("{\"schema\":1,\"enabled\":false}\n")
	if err := addInstallSupport(files, ""); err != nil {
		return nil, err
	}
	if err := addManualDrivers(files, driverArchive, e610ArchiveSHA); err != nil {
		return nil, err
	}
	return files, nil
}

func addManualDrivers(files map[string][]byte, archive []byte, expected string) error {
	if fmt.Sprintf("%x", sha256.Sum256(archive)) != expected {
		return fmt.Errorf("E610 driver archive checksum mismatch")
	}
	z, err := gzip.NewReader(bytes.NewReader(archive))
	if err != nil {
		return err
	}
	defer z.Close()
	t := tar.NewReader(z)
	var total int64
	for {
		h, err := t.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
		name := strings.TrimSuffix(h.Name, "/")
		if name != path.Clean(name) || strings.Contains(name, "\\") || (name != e610ArchiveRoot && !strings.HasPrefix(name, e610ArchiveRoot+"/")) {
			return fmt.Errorf("unexpected E610 archive member")
		}
		if h.Typeflag == tar.TypeDir {
			continue
		}
		if h.Typeflag != tar.TypeReg || h.Size < 0 || h.Size > 64<<20 || total+h.Size > 256<<20 {
			return fmt.Errorf("invalid E610 archive member type or size")
		}
		total += h.Size
		name = "e610/" + strings.TrimPrefix(name, e610ArchiveRoot+"/")
		if _, exists := files[name]; exists {
			return fmt.Errorf("duplicate E610 archive member")
		}
		files[name], err = io.ReadAll(t)
		if err != nil {
			return err
		}
	}
	for _, name := range []string{"install.sh", "targets.tsv", "SHA256SUMS", "source/ixgbe-6.4.5.tar.gz"} {
		if len(files["e610/"+name]) == 0 {
			return fmt.Errorf("missing E610 component: %s", name)
		}
	}
	return nil
}

func packManualSetup(files map[string][]byte) ([]byte, error) {
	names := make([]string, 0, len(files))
	for name := range files {
		names = append(names, name)
	}
	sort.Strings(names)
	var checks strings.Builder
	for _, name := range names {
		fmt.Fprintf(&checks, "%x  %s\n", sha256.Sum256(files[name]), name)
	}
	files["SHA256SUMS"] = []byte(checks.String())
	names = append(names, "SHA256SUMS")
	var b bytes.Buffer
	z := gzip.NewWriter(&b)
	t := tar.NewWriter(z)
	for _, name := range names {
		mode := int64(0644)
		if strings.HasSuffix(name, ".sh") || strings.HasSuffix(name, ".run") {
			mode = 0755
		}
		if name == "software-client.json" || name == "support-curl.conf" || name == "support-wget.conf" {
			mode = 0600
		}
		if err := t.WriteHeader(&tar.Header{Name: "ventoy-manual-setup/" + name, Typeflag: tar.TypeReg, Mode: mode, Size: int64(len(files[name])), ModTime: time.Date(2026, 10, 23, 0, 0, 0, 0, time.UTC)}); err != nil {
			return nil, err
		}
		if _, err := t.Write(files[name]); err != nil {
			return nil, err
		}
	}
	if err := t.Close(); err != nil {
		return nil, err
	}
	if err := z.Close(); err != nil {
		return nil, err
	}
	return b.Bytes(), nil
}

func manualSetupLauncher(bundle []byte) []byte {
	header := strings.ReplaceAll(manualLauncher, "\r\n", "\n")
	header = strings.ReplaceAll(header, "@ARCHIVE_SHA256@", fmt.Sprintf("%x", sha256.Sum256(bundle)))
	header = strings.ReplaceAll(header, "@SETUP_VERSION@", Version)
	return append([]byte(strings.TrimRight(header, "\n")+"\n"), bundle...)
}

func (s *Server) ensureManualSetupLocked() error {
	// Only the release-pinned driver archive and narrowly scoped software client
	// settings enter the bundle. Never include administrator or job credentials.
	// Configuration, CA and download capability are immutable for this server's
	// lifetime. Cache successful builds, but allow a missing archive to be added.
	if s.manualBundle != nil {
		return nil
	}
	file, err := os.Open(filepath.Join(s.config.PackageDir, e610ArchiveName))
	if err != nil {
		return err
	}
	defer file.Close()
	archive, err := io.ReadAll(io.LimitReader(file, e610ArchiveMaxSize+1))
	if err != nil {
		return err
	}
	if len(archive) > e610ArchiveMaxSize {
		return fmt.Errorf("E610 driver archive exceeds size limit")
	}
	files, err := manualSetupFiles(archive)
	if err != nil {
		return err
	}
	s.addSoftwareClient(files)
	for name, value := range s.supportSettings() {
		files[name] = value
	}
	bundle, err := packManualSetup(files)
	if err != nil {
		return err
	}
	s.manualFiles = files
	s.manualBundle = bundle
	return nil
}

func unpackManualSetupBundle(bundle []byte) (map[string][]byte, error) {
	z, err := gzip.NewReader(bytes.NewReader(bundle))
	if err != nil {
		return nil, err
	}
	defer z.Close()
	t := tar.NewReader(z)
	files := map[string][]byte{}
	for {
		h, err := t.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, err
		}
		if h.Typeflag != tar.TypeReg {
			continue
		}
		rel := strings.TrimPrefix(h.Name, "ventoy-manual-setup/")
		if rel == "SHA256SUMS" {
			continue
		}
		data, err := io.ReadAll(t)
		if err != nil {
			return nil, err
		}
		files[rel] = data
	}
	return files, nil
}

func (s *Server) manualSetupBundle() ([]byte, error) {
	s.manualBundleMu.Lock()
	defer s.manualBundleMu.Unlock()
	if err := s.ensureManualSetupLocked(); err != nil {
		return nil, err
	}
	return s.manualBundle, nil
}

func (s *Server) manualSetupPackage(format string) ([]byte, error) {
	s.manualBundleMu.Lock()
	defer s.manualBundleMu.Unlock()
	if err := s.ensureManualSetupLocked(); err != nil {
		return nil, err
	}
	if s.manualFiles == nil {
		files, err := unpackManualSetupBundle(s.manualBundle)
		if err != nil {
			return nil, err
		}
		s.manualFiles = files
	}
	switch format {
	case "deb":
		if s.manualDeb == nil {
			pkg, err := buildManualSetupDEB(s.manualFiles, Version)
			if err != nil {
				return nil, err
			}
			s.manualDeb = pkg
		}
		return s.manualDeb, nil
	case "rpm":
		if s.manualRpm == nil {
			pkg, err := buildManualSetupRPM(s.manualFiles, Version)
			if err != nil {
				return nil, err
			}
			s.manualRpm = pkg
		}
		return s.manualRpm, nil
	default:
		return nil, fmt.Errorf("unsupported package format: %s", format)
	}
}

func (s *Server) linuxManualSetup(w http.ResponseWriter, r *http.Request) {
	format := r.URL.Query().Get("format")
	if format == "deb" || format == "rpm" {
		pkg, err := s.manualSetupPackage(format)
		if err != nil {
			if errors.Is(err, fs.ErrNotExist) {
				http.Error(w, "完整配置包尚未准备好：服务器缺少已校验的 E610 驱动包", http.StatusConflict)
			} else {
				http.Error(w, "Manual setup package build failed", 500)
			}
			return
		}
		if format == "deb" {
			w.Header().Set("Content-Type", "application/vnd.debian.binary-package")
			w.Header().Set("Content-Disposition", fmt.Sprintf(`attachment; filename="%s"`, manualSetupDebFilename(Version)))
		} else {
			w.Header().Set("Content-Type", "application/x-rpm")
			w.Header().Set("Content-Disposition", fmt.Sprintf(`attachment; filename="%s"`, manualSetupRpmFilename(Version)))
		}
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-SHA256", fmt.Sprintf("%x", sha256.Sum256(pkg)))
		w.Write(pkg)
		return
	}
	var injectionPkgFmt string
	if format == "injection" {
		pkgFmt := r.URL.Query().Get("pkg")
		if pkgFmt != "" && pkgFmt != "deb" && pkgFmt != "rpm" {
			http.Error(w, "Unsupported preload package format", http.StatusBadRequest)
			return
		}
		if iso := r.URL.Query().Get("iso"); iso != "" {
			prof := suggestedProfile(iso)
			if prof == "" {
				if pkgFmt == "" {
					http.Error(w, "Cannot infer Linux package format from ISO name; specify pkg=deb or pkg=rpm", http.StatusBadRequest)
					return
				}
			} else {
				inferred, er := profilePackageFormat(prof, "")
				if er != nil || inferred == "" {
					http.Error(w, "ISO profile does not support Linux setup preload", http.StatusBadRequest)
					return
				}
				if pkgFmt != "" && pkgFmt != inferred {
					http.Error(w, "Requested pkg format conflicts with ISO profile", http.StatusBadRequest)
					return
				}
				pkgFmt = inferred
			}
		}
		if pkgFmt == "" {
			pkgFmt = "deb"
		}
		injectionPkgFmt = pkgFmt
	}
	bundle, err := s.manualSetupBundle()
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			http.Error(w, "完整配置包尚未准备好：服务器缺少已校验的 E610 驱动包", http.StatusConflict)
		} else {
			http.Error(w, "Manual setup bundle validation failed", 500)
		}
		return
	}
	if format == "injection" {
		pkg, perr := s.manualSetupPackage(injectionPkgFmt)
		if perr != nil {
			http.Error(w, "Cannot build setup package for preload hooks", 500)
			return
		}
		bundle, err = manualPreloadInjection(injectionPkgFmt, pkg, s.supportSettings())
		if err != nil {
			http.Error(w, "Cannot build installer preload hooks", 500)
			return
		}
		w.Header().Set("Content-Type", "application/gzip")
		w.Header().Set("Content-Disposition", `attachment; filename="ventoy-manual-preload.tar.gz"`)
		if iso := r.URL.Query().Get("iso"); iso != "" {
			driver, er := s.e610Media(iso)
			if er == nil && len(driver) != 0 {
				bundle, er = mergeMediaInjection(bundle, driver)
			}
			if er != nil {
				http.Error(w, "E610 media injection validation failed", 409)
				return
			}
		}
	} else if format == "run" {
		bundle = manualSetupLauncher(bundle)
		w.Header().Set("Content-Type", "application/octet-stream")
		w.Header().Set("Content-Disposition", `attachment; filename="ventoy-linux-setup.run"`)
	} else {
		w.Header().Set("Content-Type", "application/gzip")
		w.Header().Set("Content-Disposition", `attachment; filename="ventoy-manual-setup.tar.gz"`)
	}
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-SHA256", fmt.Sprintf("%x", sha256.Sum256(bundle)))
	w.Write(bundle)
}
