package center

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"crypto/md5"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"path"
	"sort"
	"strings"
	"time"
)

const (
	manualSetupPkgName       = "ventoy-linux-setup"
	manualSetupPkgRelease    = "1"
	manualSetupPkgPayloadDir = "/usr/lib/ventoy-linux-setup"
	manualSetupPkgCLIPath    = "/usr/bin/ventoy-linux-setup"
	manualSetupPkgCompPath   = "/usr/share/bash-completion/completions/ventoy-linux-setup"
	manualSetupPkgProfPath   = "/etc/profile.d/ventoy-linux-setup-completion.sh"
)

var manualSetupPkgMtime = time.Date(2026, 12, 16, 0, 0, 0, 0, time.UTC)

// manualSetupPkgVersion converts a semantic version such as "0.3.0-alpha.77"
// into an RPM/DEB-compatible upstream version "0.3.0~alpha.77" so prereleases
// sort strictly below the final release "0.3.0" in both dpkg and rpm.
func manualSetupPkgVersion(ver string) string {
	v := strings.TrimPrefix(strings.TrimSpace(ver), "v")
	if i := strings.IndexByte(v, '-'); i >= 0 {
		v = v[:i] + "~" + strings.ReplaceAll(v[i+1:], "-", ".")
	}
	return v
}

func manualSetupDebFilename(ver string) string {
	return fmt.Sprintf("%s_%s-%s_all.deb", manualSetupPkgName, manualSetupPkgVersion(ver), manualSetupPkgRelease)
}

func manualSetupRpmFilename(ver string) string {
	return fmt.Sprintf("%s-%s-%s.noarch.rpm", manualSetupPkgName, manualSetupPkgVersion(ver), manualSetupPkgRelease)
}

func manualSetupDebVersion(ver string) string {
	return manualSetupPkgVersion(ver) + "-" + manualSetupPkgRelease
}

func manualSetupRpmEVR(ver string) string {
	return "0:" + manualSetupPkgVersion(ver) + "-" + manualSetupPkgRelease
}

type pkgEntry struct {
	Path    string // absolute POSIX path starting with "/"
	Data    []byte
	Mode    uint32 // permission bits (0644, 0755, 0600, etc.)
	IsDir   bool
	Config  bool // conffile / %config(noreplace)
	OwnDir  bool // true for package-owned directories (included in RPM file list)
}

const manualSetupPkgProfileSh = `# Sourced by Bash for interactive logins.
[ -n "${BASH_VERSION-}" ] || return 0
case $- in
    *i*) if [ -r /usr/share/bash-completion/completions/ventoy-linux-setup ]; then
             . /usr/share/bash-completion/completions/ventoy-linux-setup
         fi;;
esac
`

// Package maintainer scripts follow policy 3A & 4A:
// - Installing or upgrading NEVER mutates hostname, SSH, accounts, network or software.
// - Direct rpm -e / dpkg -r removes only the setup tool and its own service units
//   when /opt/ventoy-manual/current points at this package, preserving all managed
//   business software, SSH, network, kernel policy, hostname and OSC settings.
const manualSetupPkgPostinst = `#!/bin/sh
set -eu
exit 0
`

const manualSetupPkgDebPrerm = `#!/bin/sh
set -eu
case "${1:-}" in
    remove)
        if [ -f /var/lib/ventoy-center/manual-init/setup-source ] &&
           [ "$(cat /var/lib/ventoy-center/manual-init/setup-source 2>/dev/null || true)" = package ]; then
            for u in ventoy-package-update.timer ventoy-package-update.service ventoy-manual-init.service; do
                if [ -f "/etc/systemd/system/$u" ] && [ ! -L "/etc/systemd/system/$u" ]; then
                    a=$(sha256sum "/etc/systemd/system/$u" 2>/dev/null | cut -d' ' -f1 || true)
                    b=$(sha256sum "/usr/lib/ventoy-linux-setup/$u" 2>/dev/null | cut -d' ' -f1 || true)
                    c=$(sha256sum "/opt/ventoy-manual/current/$u" 2>/dev/null | cut -d' ' -f1 || true)
                    if [ -n "$a" ] && { [ "$a" = "$b" ] || [ "$a" = "$c" ]; }; then
                        if [ -d /run/systemd/system ]; then
                            systemctl stop "$u" >/dev/null 2>&1 || true
                            systemctl disable "$u" >/dev/null 2>&1 || true
                        fi
                        rm -f -- "/etc/systemd/system/$u"
                    fi
                fi
            done
        fi
        if [ -d /usr/lib/ventoy-linux-setup ] && [ ! -L /usr/lib/ventoy-linux-setup ]; then
            rm -rf -- /usr/lib/ventoy-linux-setup/__pycache__
            rm -f -- /usr/lib/ventoy-linux-setup/*.pyc
        fi
        if [ -f /var/lib/ventoy-center/manual-init/configured ] && [ ! -f /var/lib/ventoy-center/manual-init/uninstalling ]; then
            echo "ventoy-linux-setup removed; managed software, SSH, accounts, network, kernel policy and hostname were preserved." >&2
        fi
        ;;
esac
exit 0
`

const manualSetupPkgDebPostrm = `#!/bin/sh
set -eu
case "${1:-}" in
    remove|purge)
        if [ -d /run/systemd/system ]; then
            systemctl daemon-reload >/dev/null 2>&1 || true
        fi
        ;;
esac
exit 0
`

const manualSetupPkgRpmPreun = `if [ "${1:-0}" -eq 0 ]; then
    if [ -f /var/lib/ventoy-center/manual-init/setup-source ] &&
       [ "$(cat /var/lib/ventoy-center/manual-init/setup-source 2>/dev/null || true)" = package ]; then
        for u in ventoy-package-update.timer ventoy-package-update.service ventoy-manual-init.service; do
            if [ -f "/etc/systemd/system/$u" ] && [ ! -L "/etc/systemd/system/$u" ]; then
                a=$(sha256sum "/etc/systemd/system/$u" 2>/dev/null | cut -d' ' -f1 || true)
                b=$(sha256sum "/usr/lib/ventoy-linux-setup/$u" 2>/dev/null | cut -d' ' -f1 || true)
                c=$(sha256sum "/opt/ventoy-manual/current/$u" 2>/dev/null | cut -d' ' -f1 || true)
                if [ -n "$a" ] && { [ "$a" = "$b" ] || [ "$a" = "$c" ]; }; then
                    if [ -d /run/systemd/system ]; then
                        systemctl stop "$u" >/dev/null 2>&1 || true
                        systemctl disable "$u" >/dev/null 2>&1 || true
                    fi
                    rm -f -- "/etc/systemd/system/$u"
                fi
            fi
        done
    fi
    if [ -d /usr/lib/ventoy-linux-setup ] && [ ! -L /usr/lib/ventoy-linux-setup ]; then
        rm -rf -- /usr/lib/ventoy-linux-setup/__pycache__
        rm -f -- /usr/lib/ventoy-linux-setup/*.pyc
    fi
    if [ -f /var/lib/ventoy-center/manual-init/configured ] && [ ! -f /var/lib/ventoy-center/manual-init/uninstalling ]; then
        echo "ventoy-linux-setup removed; managed software, SSH, accounts, network, kernel policy and hostname were preserved." >&2
    fi
fi
exit 0
`

const manualSetupPkgRpmPostun = `if [ "${1:-0}" -eq 0 ] && [ -d /run/systemd/system ]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi
exit 0
`

const manualSetupPkgRpmPostin = `exit 0
`

func manualSetupCLIBytes(ver string) []byte {
	body := strings.ReplaceAll(manualCLI, "\r\n", "\n")
	body = strings.ReplaceAll(body, "@SETUP_VERSION@", ver)
	return []byte(body)
}

func manualSetupPayloadMode(name string) uint32 {
	if name == "software-client.json" || name == "support-curl.conf" || name == "support-wget.conf" {
		return 0600
	}
	if strings.HasSuffix(name, ".sh") || strings.HasSuffix(name, ".run") {
		return 0755
	}
	return 0644
}

func manualSetupPackageEntries(bundleFiles map[string][]byte, ver string) ([]pkgEntry, error) {
	// Ensure SHA256SUMS covers every payload file except SHA256SUMS itself.
	names := make([]string, 0, len(bundleFiles))
	for name := range bundleFiles {
		if name == "SHA256SUMS" {
			continue
		}
		if name == "" || strings.HasPrefix(name, "/") || strings.Contains(name, "\\") || path.Clean(name) != name || strings.HasPrefix(name, "..") {
			return nil, fmt.Errorf("unsafe manual setup payload path: %q", name)
		}
		names = append(names, name)
	}
	sort.Strings(names)
	var sums strings.Builder
	for _, name := range names {
		fmt.Fprintf(&sums, "%x  %s\n", sha256.Sum256(bundleFiles[name]), name)
	}
	sumsBytes := []byte(sums.String())

	compData, ok := bundleFiles["ventoy-setup-completion.bash"]
	if !ok {
		raw, err := manualAssets.ReadFile("assets/manual/ventoy-setup-completion.bash")
		if err != nil {
			return nil, fmt.Errorf("missing ventoy-setup-completion.bash in manual setup files: %w", err)
		}
		compData = bytes.ReplaceAll(raw, []byte("\r\n"), []byte("\n"))
	}

	ownDirs := map[string]bool{manualSetupPkgPayloadDir: true}
	var entries []pkgEntry

	// Package-owned payload files under /usr/lib/ventoy-linux-setup/
	allPayload := append(append([]string{}, names...), "SHA256SUMS")
	sort.Strings(allPayload)
	for _, rel := range allPayload {
		data := bundleFiles[rel]
		if rel == "SHA256SUMS" {
			data = sumsBytes
		}
		full := manualSetupPkgPayloadDir + "/" + rel
		for dir := path.Dir(full); len(dir) >= len(manualSetupPkgPayloadDir); dir = path.Dir(dir) {
			ownDirs[dir] = true
			if dir == manualSetupPkgPayloadDir {
				break
			}
		}
		entries = append(entries, pkgEntry{
			Path: full,
			Data: data,
			Mode: manualSetupPayloadMode(rel),
		})
	}
	for dir := range ownDirs {
		entries = append(entries, pkgEntry{
			Path:   dir,
			Mode:   0755,
			IsDir:  true,
			OwnDir: true,
		})
	}
	// CLI entrypoint and Bash completion files (system parent dirs are NOT owned by RPM).
	entries = append(entries,
		pkgEntry{Path: manualSetupPkgCLIPath, Data: manualSetupCLIBytes(ver), Mode: 0755},
		pkgEntry{Path: manualSetupPkgCompPath, Data: compData, Mode: 0644},
		pkgEntry{Path: manualSetupPkgProfPath, Data: []byte(manualSetupPkgProfileSh), Mode: 0644, Config: true},
	)
	sort.Slice(entries, func(i, j int) bool {
		return entries[i].Path < entries[j].Path
	})
	return entries, nil
}

// buildManualSetupDEB produces a standard Debian binary package (.deb) with
// zero external dependencies beyond Essential `bash`.
func buildManualSetupDEB(bundleFiles map[string][]byte, ver string) ([]byte, error) {
	entries, err := manualSetupPackageEntries(bundleFiles, ver)
	if err != nil {
		return nil, err
	}

	// Build data.tar.gz with explicit parent directories (Debian convention).
	dirSet := map[string]bool{"": true}
	var totalBytes int64
	var md5Lines []string
	var conffiles []string
	for _, e := range entries {
		rel := strings.TrimPrefix(e.Path, "/")
		for d := path.Dir(rel); d != "." && d != "/"; d = path.Dir(d) {
			dirSet[d] = true
		}
		if e.IsDir {
			dirSet[rel] = true
			continue
		}
		totalBytes += int64(len(e.Data))
		if e.Config {
			conffiles = append(conffiles, e.Path)
		} else {
			sum := md5.Sum(e.Data)
			md5Lines = append(md5Lines, fmt.Sprintf("%x  %s\n", sum, rel))
		}
	}
	sort.Strings(md5Lines)
	sort.Strings(conffiles)

	dirs := make([]string, 0, len(dirSet))
	for d := range dirSet {
		dirs = append(dirs, d)
	}
	sort.Strings(dirs)

	var dataBuf bytes.Buffer
	gzData, err := gzip.NewWriterLevel(&dataBuf, gzip.DefaultCompression)
	if err != nil {
		return nil, err
	}
	twData := tar.NewWriter(gzData)
	for _, d := range dirs {
		name := "./"
		if d != "" {
			name = "./" + d + "/"
		}
		if err := twData.WriteHeader(&tar.Header{
			Name:     name,
			Typeflag: tar.TypeDir,
			Mode:     0755,
			Uid:      0,
			Gid:      0,
			Uname:    "root",
			Gname:    "root",
			ModTime:  manualSetupPkgMtime,
			Format:   tar.FormatGNU,
		}); err != nil {
			return nil, err
		}
	}
	for _, e := range entries {
		if e.IsDir {
			continue
		}
		name := "./" + strings.TrimPrefix(e.Path, "/")
		if err := twData.WriteHeader(&tar.Header{
			Name:     name,
			Typeflag: tar.TypeReg,
			Mode:     int64(e.Mode),
			Size:     int64(len(e.Data)),
			Uid:      0,
			Gid:      0,
			Uname:    "root",
			Gname:    "root",
			ModTime:  manualSetupPkgMtime,
			Format:   tar.FormatGNU,
		}); err != nil {
			return nil, err
		}
		if _, err := twData.Write(e.Data); err != nil {
			return nil, err
		}
	}
	if err := twData.Close(); err != nil {
		return nil, err
	}
	if err := gzData.Close(); err != nil {
		return nil, err
	}

	// Build control.tar.gz
	installedKiB := (totalBytes + 1023) / 1024
	if installedKiB < 1 {
		installedKiB = 1
	}
	controlText := fmt.Sprintf(
		"Package: %s\nVersion: %s\nArchitecture: all\nMaintainer: Ventoy Center <noreply@localhost>\nInstalled-Size: %d\nDepends: bash\nSection: admin\nPriority: optional\nDescription: Ventoy Center Linux post-install configuration and software setup\n Configures hostname, SSH, accounts, DHCP, kernel/update policy, optional\n Intel E610 offline drivers, and center software packages on booted Linux hosts.\n",
		manualSetupPkgName, manualSetupDebVersion(ver), installedKiB,
	)
	var ctrlBuf bytes.Buffer
	gzCtrl, err := gzip.NewWriterLevel(&ctrlBuf, gzip.DefaultCompression)
	if err != nil {
		return nil, err
	}
	twCtrl := tar.NewWriter(gzCtrl)
	if err := twCtrl.WriteHeader(&tar.Header{
		Name: "./", Typeflag: tar.TypeDir, Mode: 0755, Uid: 0, Gid: 0, Uname: "root", Gname: "root", ModTime: manualSetupPkgMtime, Format: tar.FormatGNU,
	}); err != nil {
		return nil, err
	}
	ctrlFiles := []struct {
		name string
		mode int64
		data []byte
	}{
		{"./conffiles", 0644, []byte(strings.Join(conffiles, "\n") + "\n")},
		{"./control", 0644, []byte(controlText)},
		{"./md5sums", 0644, []byte(strings.Join(md5Lines, ""))},
		{"./postinst", 0755, []byte(manualSetupPkgPostinst)},
		{"./postrm", 0755, []byte(manualSetupPkgDebPostrm)},
		{"./prerm", 0755, []byte(manualSetupPkgDebPrerm)},
	}
	for _, cf := range ctrlFiles {
		if err := twCtrl.WriteHeader(&tar.Header{
			Name: cf.name, Typeflag: tar.TypeReg, Mode: cf.mode, Size: int64(len(cf.data)),
			Uid: 0, Gid: 0, Uname: "root", Gname: "root", ModTime: manualSetupPkgMtime, Format: tar.FormatGNU,
		}); err != nil {
			return nil, err
		}
		if _, err := twCtrl.Write(cf.data); err != nil {
			return nil, err
		}
	}
	if err := twCtrl.Close(); err != nil {
		return nil, err
	}
	if err := gzCtrl.Close(); err != nil {
		return nil, err
	}

	// Assemble GNU ar archive
	var ar bytes.Buffer
	ar.WriteString("!<arch>\n")
	writeArMember := func(name string, payload []byte) {
		hdr := fmt.Sprintf("%-16s%-12d%-6d%-6d%-8o%-10d`\n",
			name, manualSetupPkgMtime.Unix(), 0, 0, 0100644, len(payload))
		ar.WriteString(hdr)
		ar.Write(payload)
		if len(payload)%2 == 1 {
			ar.WriteByte('\n')
		}
	}
	writeArMember("debian-binary", []byte("2.0\n"))
	writeArMember("control.tar.gz", ctrlBuf.Bytes())
	writeArMember("data.tar.gz", dataBuf.Bytes())
	return ar.Bytes(), nil
}

// RPM binary builder (v3.0 lead + header-style signature + immutable main header + gzip newc CPIO).
// Uses gzip payload and SHA-256 digests so the exact same .noarch.rpm installs natively via
// `rpm -Uvh` on CentOS 7 (RPM 4.11) through Rocky/RHEL 10 (RPM 4.19) with zero extra dependencies.

const (
	rpmTypeInt16       = 3
	rpmTypeInt32       = 4
	rpmTypeString      = 6
	rpmTypeBin         = 7
	rpmTypeStringArray = 8
	rpmTypeI18NString  = 9

	rpmSenseLess         = 1 << 1
	rpmSenseEqual        = 1 << 3
	rpmSenseInterp       = 1 << 8
	rpmSenseScriptPost   = 1 << 10
	rpmSenseScriptPreUn  = 1 << 11
	rpmSenseScriptPostUn = 1 << 12
	rpmSenseRPMLib       = 1 << 24

	rpmFileConfig    = 1 << 0
	rpmFileNoReplace = 1 << 4
)

type rpmTagEntry struct {
	tag   uint32
	typ   uint32
	count uint32
	data  []byte
	align int
}

type rpmHeaderBuilder struct {
	entries []rpmTagEntry
}

func (h *rpmHeaderBuilder) addInt16(tag uint32, vals []uint16) {
	buf := make([]byte, len(vals)*2)
	for i, v := range vals {
		binary.BigEndian.PutUint16(buf[i*2:], v)
	}
	h.entries = append(h.entries, rpmTagEntry{tag: tag, typ: rpmTypeInt16, count: uint32(len(vals)), data: buf, align: 2})
}

func (h *rpmHeaderBuilder) addInt32(tag uint32, vals []uint32) {
	buf := make([]byte, len(vals)*4)
	for i, v := range vals {
		binary.BigEndian.PutUint32(buf[i*4:], v)
	}
	h.entries = append(h.entries, rpmTagEntry{tag: tag, typ: rpmTypeInt32, count: uint32(len(vals)), data: buf, align: 4})
}

func (h *rpmHeaderBuilder) addString(tag uint32, val string) {
	h.entries = append(h.entries, rpmTagEntry{tag: tag, typ: rpmTypeString, count: 1, data: append([]byte(val), 0), align: 1})
}

func (h *rpmHeaderBuilder) addI18NString(tag uint32, val string) {
	h.entries = append(h.entries, rpmTagEntry{tag: tag, typ: rpmTypeI18NString, count: 1, data: append([]byte(val), 0), align: 1})
}

func (h *rpmHeaderBuilder) addStringArray(tag uint32, vals []string) {
	var buf bytes.Buffer
	for _, s := range vals {
		buf.WriteString(s)
		buf.WriteByte(0)
	}
	h.entries = append(h.entries, rpmTagEntry{tag: tag, typ: rpmTypeStringArray, count: uint32(len(vals)), data: buf.Bytes(), align: 1})
}

func (h *rpmHeaderBuilder) addBin(tag uint32, val []byte) {
	cp := append([]byte(nil), val...)
	h.entries = append(h.entries, rpmTagEntry{tag: tag, typ: rpmTypeBin, count: uint32(len(cp)), data: cp, align: 1})
}

func (h *rpmHeaderBuilder) marshal(regionTag uint32) []byte {
	sort.Slice(h.entries, func(i, j int) bool {
		return h.entries[i].tag < h.entries[j].tag
	})
	var store bytes.Buffer
	indexEntries := make([][4]uint32, 0, len(h.entries)+1)
	// Reserve slot 0 for the immutable region tag (62 for signature, 63 for main header).
	indexEntries = append(indexEntries, [4]uint32{regionTag, rpmTypeBin, 0, 16})
	for _, e := range h.entries {
		if e.align > 1 {
			if rem := store.Len() % e.align; rem != 0 {
				store.Write(make([]byte, e.align-rem))
			}
		}
		off := uint32(store.Len())
		store.Write(e.data)
		indexEntries = append(indexEntries, [4]uint32{e.tag, e.typ, off, e.count})
	}
	regionOff := uint32(store.Len())
	indexEntries[0][2] = regionOff
	nindex := uint32(len(indexEntries))
	// Immutable region trailer: negative offset of -(nindex * 16).
	trailer := make([]byte, 16)
	binary.BigEndian.PutUint32(trailer[0:4], regionTag)
	binary.BigEndian.PutUint32(trailer[4:8], rpmTypeBin)
	negOff := -int32(nindex * 16)
	binary.BigEndian.PutUint32(trailer[8:12], uint32(negOff))
	binary.BigEndian.PutUint32(trailer[12:16], 16)
	store.Write(trailer)

	var out bytes.Buffer
	out.Write([]byte{0x8e, 0xad, 0xe8, 0x01, 0x00, 0x00, 0x00, 0x00})
	_ = binary.Write(&out, binary.BigEndian, nindex)
	_ = binary.Write(&out, binary.BigEndian, uint32(store.Len()))
	for _, ie := range indexEntries {
		_ = binary.Write(&out, binary.BigEndian, ie[0])
		_ = binary.Write(&out, binary.BigEndian, ie[1])
		_ = binary.Write(&out, binary.BigEndian, ie[2])
		_ = binary.Write(&out, binary.BigEndian, ie[3])
	}
	out.Write(store.Bytes())
	return out.Bytes()
}

func writeCpioNewcEntry(w *bytes.Buffer, ino uint32, mode uint32, nlink uint32, mtime uint32, name string, data []byte) {
	nameBytes := append([]byte(name), 0)
	header := fmt.Sprintf("070701%08X%08X%08X%08X%08X%08X%08X%08X%08X%08X%08X%08X%08X",
		ino, mode, 0, 0, nlink, mtime, uint32(len(data)), 0, 0, 0, 0, uint32(len(nameBytes)), 0)
	w.WriteString(header)
	w.Write(nameBytes)
	if pad := (4 - (w.Len() % 4)) % 4; pad != 0 {
		w.Write(make([]byte, pad))
	}
	if len(data) > 0 {
		w.Write(data)
		if pad := (4 - (w.Len() % 4)) % 4; pad != 0 {
			w.Write(make([]byte, pad))
		}
	}
}

// buildManualSetupRPM produces a standard noarch RPM package with gzip CPIO
// payload, SHA-256 header/payload/file digests, and zero external dependencies
// beyond /bin/sh and /bin/bash.
func buildManualSetupRPM(bundleFiles map[string][]byte, ver string) ([]byte, error) {
	entries, err := manualSetupPackageEntries(bundleFiles, ver)
	if err != nil {
		return nil, err
	}
	pkgVer := manualSetupPkgVersion(ver)
	mtime := uint32(manualSetupPkgMtime.Unix())

	// Build uncompressed SVR4 newc CPIO archive and matching RPM file metadata arrays.
	var cpioBuf bytes.Buffer
	dirIndexMap := map[string]uint32{}
	var dirNames []string
	var dirIndexes []uint32
	var baseNames []string
	var fileSizes []uint32
	var fileModes []uint16
	var fileRdevs []uint16
	var fileMtimes []uint32
	var fileDigests []string
	var fileLinkTos []string
	var fileFlags []uint32
	var fileUserNames []string
	var fileGroupNames []string
	var fileVerifyFlags []uint32
	var fileDevices []uint32
	var fileInodes []uint32
	var fileLangs []string
	var totalFileSize uint32

	for i, e := range entries {
		ino := uint32(i + 1)
		var fullMode uint32
		var nlink uint32
		var digestHex string
		var size uint32
		if e.IsDir {
			fullMode = 0040000 | e.Mode
			nlink = 2
		} else {
			fullMode = 0100000 | e.Mode
			nlink = 1
			size = uint32(len(e.Data))
			totalFileSize += size
			sum := sha256.Sum256(e.Data)
			digestHex = hex.EncodeToString(sum[:])
		}
		writeCpioNewcEntry(&cpioBuf, ino, fullMode, nlink, mtime, "."+e.Path, e.Data)

		dir := path.Dir(e.Path)
		if !strings.HasSuffix(dir, "/") {
			dir += "/"
		}
		dirIdx, exists := dirIndexMap[dir]
		if !exists {
			dirIdx = uint32(len(dirNames))
			dirIndexMap[dir] = dirIdx
			dirNames = append(dirNames, dir)
		}
		dirIndexes = append(dirIndexes, dirIdx)
		baseNames = append(baseNames, path.Base(e.Path))
		fileSizes = append(fileSizes, size)
		fileModes = append(fileModes, uint16(fullMode))
		fileRdevs = append(fileRdevs, 0)
		fileMtimes = append(fileMtimes, mtime)
		fileDigests = append(fileDigests, digestHex)
		fileLinkTos = append(fileLinkTos, "")
		var flags uint32
		if e.Config {
			flags = rpmFileConfig | rpmFileNoReplace
		}
		fileFlags = append(fileFlags, flags)
		fileUserNames = append(fileUserNames, "root")
		fileGroupNames = append(fileGroupNames, "root")
		fileVerifyFlags = append(fileVerifyFlags, 0xffffffff)
		fileDevices = append(fileDevices, 1)
		fileInodes = append(fileInodes, ino)
		fileLangs = append(fileLangs, "")
	}
	writeCpioNewcEntry(&cpioBuf, 0, 0, 1, 0, "TRAILER!!!", nil)
	uncompressedBytes := cpioBuf.Bytes()
	uncompressedPayloadSize := uint32(len(uncompressedBytes))
	uncompressedSHA256 := sha256.Sum256(uncompressedBytes)

	var payloadBuf bytes.Buffer
	gz, err := gzip.NewWriterLevel(&payloadBuf, 6)
	if err != nil {
		return nil, err
	}
	if _, err := gz.Write(uncompressedBytes); err != nil {
		return nil, err
	}
	if err := gz.Close(); err != nil {
		return nil, err
	}
	payloadBytes := payloadBuf.Bytes()
	payloadSHA256 := sha256.Sum256(payloadBytes)

	// Main RPM header (region tag 63)
	var hdr rpmHeaderBuilder
	hdr.addStringArray(100, []string{"C"}) // HEADERI18NTABLE
	hdr.addString(1000, manualSetupPkgName)
	hdr.addString(1001, pkgVer)
	hdr.addString(1002, manualSetupPkgRelease)
	hdr.addI18NString(1004, "Ventoy Center Linux post-install configuration and software setup")
	hdr.addI18NString(1005, "Configures hostname, SSH, accounts, DHCP, kernel/update policy, optional Intel E610 offline drivers, and center software packages on booted Linux hosts.")
	hdr.addInt32(1006, []uint32{mtime})
	hdr.addString(1007, "ventoy-center")
	hdr.addInt32(1009, []uint32{totalFileSize})
	hdr.addString(1014, "Proprietary")
	hdr.addI18NString(1016, "System Environment/Base")
	hdr.addString(1021, "linux")
	hdr.addString(1022, "noarch")
	hdr.addString(1024, manualSetupPkgRpmPostin)
	hdr.addString(1025, manualSetupPkgRpmPreun)
	hdr.addString(1026, manualSetupPkgRpmPostun)
	hdr.addInt32(1028, fileSizes)
	hdr.addInt16(1030, fileModes)
	hdr.addInt16(1033, fileRdevs)
	hdr.addInt32(1034, fileMtimes)
	hdr.addStringArray(1035, fileDigests)
	hdr.addStringArray(1036, fileLinkTos)
	hdr.addInt32(1037, fileFlags)
	hdr.addStringArray(1039, fileUserNames)
	hdr.addStringArray(1040, fileGroupNames)
	// SOURCERPM is required for rpm to classify this as a binary (non-source) package.
	hdr.addString(1044, manualSetupPkgName+"-"+pkgVer+"-"+manualSetupPkgRelease+".src.rpm")
	hdr.addInt32(1045, fileVerifyFlags)
	hdr.addStringArray(1047, []string{manualSetupPkgName})
	reqFlags := []uint32{
		0,
		rpmSenseInterp | rpmSenseScriptPost | rpmSenseScriptPreUn | rpmSenseScriptPostUn,
		rpmSenseRPMLib | rpmSenseLess | rpmSenseEqual,
		rpmSenseRPMLib | rpmSenseLess | rpmSenseEqual,
		rpmSenseRPMLib | rpmSenseLess | rpmSenseEqual,
	}
	reqNames := []string{
		"/bin/bash",
		"/bin/sh",
		"rpmlib(CompressedFileNames)",
		"rpmlib(FileDigests)",
		"rpmlib(PayloadFilesHavePrefix)",
	}
	reqVers := []string{
		"",
		"",
		"3.0.4-1",
		"4.6.0-1",
		"4.0-1",
	}
	if strings.Contains(pkgVer, "~") {
		reqFlags = append(reqFlags, rpmSenseRPMLib|rpmSenseLess|rpmSenseEqual)
		reqNames = append(reqNames, "rpmlib(TildeInVersions)")
		reqVers = append(reqVers, "4.10.0-1")
	}
	hdr.addInt32(1048, reqFlags)
	hdr.addStringArray(1049, reqNames)
	hdr.addStringArray(1050, reqVers)
	hdr.addString(1086, "/bin/sh")
	hdr.addString(1087, "/bin/sh")
	hdr.addString(1088, "/bin/sh")
	hdr.addInt32(1095, fileDevices)
	hdr.addInt32(1096, fileInodes)
	hdr.addStringArray(1097, fileLangs)
	hdr.addInt32(1112, []uint32{rpmSenseEqual})
	hdr.addStringArray(1113, []string{pkgVer + "-" + manualSetupPkgRelease})
	hdr.addInt32(1116, dirIndexes)
	hdr.addStringArray(1117, baseNames)
	hdr.addStringArray(1118, dirNames)
	hdr.addString(1124, "cpio")
	hdr.addString(1125, "gzip")
	hdr.addString(1126, "6")
	hdr.addInt32(5011, []uint32{8}) // FILEDIGESTALGO = SHA256
	hdr.addString(5062, "utf-8")    // ENCODING
	hdr.addStringArray(5092, []string{hex.EncodeToString(payloadSHA256[:])})
	hdr.addInt32(5093, []uint32{8}) // PAYLOADDIGESTALGO = SHA256
	hdr.addStringArray(5097, []string{hex.EncodeToString(uncompressedSHA256[:])})

	mainHeader := hdr.marshal(63)

	// Signature header (region tag 62)
	hdrSHA1 := sha1.Sum(mainHeader)
	hdrSHA256 := sha256.Sum256(mainHeader)
	md5Hash := md5.New()
	_, _ = md5Hash.Write(mainHeader)
	_, _ = md5Hash.Write(payloadBytes)
	sigMD5 := md5Hash.Sum(nil)

	var sig rpmHeaderBuilder
	sig.addString(269, hex.EncodeToString(hdrSHA1[:]))   // RPMSIGTAG_SHA1
	sig.addString(273, hex.EncodeToString(hdrSHA256[:])) // RPMSIGTAG_SHA256
	sig.addInt32(1000, []uint32{uint32(len(mainHeader) + len(payloadBytes))})
	sig.addBin(1004, sigMD5)
	sig.addInt32(1007, []uint32{uncompressedPayloadSize})
	sigHeader := sig.marshal(62)

	// Lead (96 bytes)
	lead := make([]byte, 96)
	copy(lead[0:4], []byte{0xed, 0xab, 0xee, 0xdb})
	lead[4] = 3 // major
	lead[5] = 0 // minor
	binary.BigEndian.PutUint16(lead[6:8], 0)   // binary package
	binary.BigEndian.PutUint16(lead[8:10], 1)  // arch num (matches real noarch RPMs; header ARCH is authoritative)
	nevra := manualSetupPkgName + "-" + pkgVer + "-" + manualSetupPkgRelease
	if len(nevra) > 65 {
		nevra = nevra[:65]
	}
	copy(lead[10:76], []byte(nevra))
	binary.BigEndian.PutUint16(lead[76:78], 1) // Linux
	binary.BigEndian.PutUint16(lead[78:80], 5) // Header-style signature

	var rpmOut bytes.Buffer
	rpmOut.Write(lead)
	rpmOut.Write(sigHeader)
	if pad := (8 - (len(sigHeader) % 8)) % 8; pad != 0 {
		rpmOut.Write(make([]byte, pad))
	}
	rpmOut.Write(mainHeader)
	rpmOut.Write(payloadBytes)
	return rpmOut.Bytes(), nil
}
