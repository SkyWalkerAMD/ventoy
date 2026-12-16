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
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func sampleManualSetupFiles(t *testing.T, ver string) map[string][]byte {
	t.Helper()
	files := map[string][]byte{}
	err := fs.WalkDir(manualAssets, "assets/manual", func(name string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		data, err := manualAssets.ReadFile(name)
		if err != nil {
			return err
		}
		files[strings.TrimPrefix(name, "assets/manual/")] = bytes.ReplaceAll(data, []byte("\r\n"), []byte("\n"))
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	policy, err := render("linux-update-policy.sh", renderData{KernelPackages: kernelPackagePatterns()})
	if err != nil {
		t.Fatal(err)
	}
	files["linux-update-policy.sh"] = []byte(policy)
	files["safe-server-init.sh"] = []byte(serverInit)
	files["VERSION"] = []byte(ver + "\n")
	files["software-client.json"] = []byte("{\"schema\":1,\"enabled\":false}\n")
	files["support-curl.conf"] = []byte("header = \"Authorization: Bearer fixture\"\n")
	files["support-wget.conf"] = []byte("header = Authorization: Bearer fixture\n")
	if err := addInstallSupport(files, ""); err != nil {
		t.Fatal(err)
	}
	files["e610/install.sh"] = []byte("#!/bin/sh\nexit 0\n")
	files["e610/targets.tsv"] = []byte("test\t1\t2\tnative\t.\n")
	return files
}

func TestManualSetupPkgVersionOrdering(t *testing.T) {
	if got := manualSetupPkgVersion("0.3.0-alpha.77"); got != "0.3.0~alpha.77" {
		t.Fatalf("pkg version = %q", got)
	}
	if got := manualSetupPkgVersion("v0.3.0"); got != "0.3.0" {
		t.Fatalf("release pkg version = %q", got)
	}
	if got := manualSetupDebFilename("0.3.0-alpha.77"); got != "ventoy-linux-setup_0.3.0~alpha.77-1_all.deb" {
		t.Fatalf("deb filename = %q", got)
	}
	if got := manualSetupRpmFilename("0.3.0-alpha.77"); got != "ventoy-linux-setup-0.3.0~alpha.77-1.noarch.rpm" {
		t.Fatalf("rpm filename = %q", got)
	}
	if got := manualSetupDebVersion("0.3.0-alpha.77"); got != "0.3.0~alpha.77-1" {
		t.Fatalf("deb version = %q", got)
	}
	if got := manualSetupRpmEVR("0.3.0-alpha.77"); got != "0:0.3.0~alpha.77-1" {
		t.Fatalf("rpm EVR = %q", got)
	}
}

func parseArMembers(t *testing.T, data []byte) map[string][]byte {
	t.Helper()
	if !bytes.HasPrefix(data, []byte("!<arch>\n")) {
		t.Fatalf("missing ar magic")
	}
	pos := 8
	out := map[string][]byte{}
	for pos < len(data) {
		if pos+60 > len(data) {
			t.Fatalf("truncated ar header at %d", pos)
		}
		hdr := string(data[pos : pos+60])
		if !strings.HasSuffix(hdr, "`\n") {
			t.Fatalf("invalid ar header terminator at %d", pos)
		}
		name := strings.TrimSpace(hdr[0:16])
		sizeStr := strings.TrimSpace(hdr[48:58])
		size, err := strconv.Atoi(sizeStr)
		if err != nil {
			t.Fatalf("bad ar size %q: %v", sizeStr, err)
		}
		pos += 60
		if pos+size > len(data) {
			t.Fatalf("truncated ar body for %s", name)
		}
		out[name] = append([]byte(nil), data[pos:pos+size]...)
		pos += size
		if size%2 == 1 {
			pos++
		}
	}
	return out
}

func readTarGz(t *testing.T, gzData []byte) (map[string][]byte, map[string]int64) {
	t.Helper()
	gz, err := gzip.NewReader(bytes.NewReader(gzData))
	if err != nil {
		t.Fatal(err)
	}
	defer gz.Close()
	tr := tar.NewReader(gz)
	files := map[string][]byte{}
	modes := map[string]int64{}
	for {
		h, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		modes[h.Name] = h.Mode
		if h.Typeflag == tar.TypeReg {
			b, err := io.ReadAll(tr)
			if err != nil {
				t.Fatal(err)
			}
			files[h.Name] = b
		}
	}
	return files, modes
}

func TestManualSetupDEBStructure(t *testing.T) {
	files := sampleManualSetupFiles(t, Version)
	deb1, err := buildManualSetupDEB(files, Version)
	if err != nil {
		t.Fatal(err)
	}
	deb2, err := buildManualSetupDEB(files, Version)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(deb1, deb2) {
		t.Fatal("DEB build is not deterministic")
	}

	ar := parseArMembers(t, deb1)
	if string(ar["debian-binary"]) != "2.0\n" {
		t.Fatalf("debian-binary = %q", ar["debian-binary"])
	}
	ctrlFiles, ctrlModes := readTarGz(t, ar["control.tar.gz"])
	control := string(ctrlFiles["./control"])
	for _, want := range []string{
		"Package: ventoy-linux-setup\n",
		"Version: " + manualSetupDebVersion(Version) + "\n",
		"Architecture: all\n",
		"Depends: bash\n",
	} {
		if !strings.Contains(control, want) {
			t.Fatalf("control missing %q:\n%s", want, control)
		}
	}
	if strings.Contains(control, "python") || strings.Contains(control, "curl") {
		t.Fatalf("DEB must not require external packages:\n%s", control)
	}
	for _, script := range []string{"./postinst", "./prerm", "./postrm"} {
		if ctrlModes[script] != 0755 {
			t.Fatalf("%s mode = %o, want 0755", script, ctrlModes[script])
		}
	}
	if string(ctrlFiles["./conffiles"]) != manualSetupPkgProfPath+"\n" {
		t.Fatalf("conffiles = %q", ctrlFiles["./conffiles"])
	}

	dataFiles, dataModes := readTarGz(t, ar["data.tar.gz"])
	if dataModes["./usr/bin/ventoy-linux-setup"] != 0755 {
		t.Fatalf("CLI mode = %o", dataModes["./usr/bin/ventoy-linux-setup"])
	}
	for _, priv := range []string{"software-client.json", "support-curl.conf", "support-wget.conf"} {
		if got := dataModes["./usr/lib/ventoy-linux-setup/"+priv]; got != 0600 {
			t.Fatalf("%s mode = %o, want 0600", priv, got)
		}
	}
	comp := string(dataFiles["./usr/share/bash-completion/completions/ventoy-linux-setup"])
	if !strings.Contains(comp, "ventoy-linux-setup\n") && !strings.HasSuffix(comp, "ventoy-linux-setup") {
		t.Fatalf("completion missing packaged command: %s", comp)
	}
	// Verify every non-conffile has a matching md5sums entry and conffiles are omitted.
	md5Map := map[string]string{}
	for _, line := range strings.Split(strings.TrimSpace(string(ctrlFiles["./md5sums"])), "\n") {
		parts := strings.SplitN(line, "  ", 2)
		if len(parts) != 2 {
			t.Fatalf("bad md5sums line: %q", line)
		}
		md5Map[parts[1]] = parts[0]
	}
	for name, body := range dataFiles {
		rel := strings.TrimPrefix(name, "./")
		if "/"+rel == manualSetupPkgProfPath {
			if _, exists := md5Map[rel]; exists {
				t.Fatalf("conffile %s must not be in md5sums", rel)
			}
			continue
		}
		want := fmt.Sprintf("%x", md5.Sum(body))
		if md5Map[rel] != want {
			t.Fatalf("md5 mismatch for %s: got %q want %q", rel, md5Map[rel], want)
		}
	}
	// Verify payload SHA256SUMS validates all files under /usr/lib/ventoy-linux-setup.
	sums := string(dataFiles["./usr/lib/ventoy-linux-setup/SHA256SUMS"])
	for _, line := range strings.Split(strings.TrimSpace(sums), "\n") {
		parts := strings.SplitN(line, "  ", 2)
		if len(parts) != 2 {
			t.Fatalf("bad SHA256SUMS line: %q", line)
		}
		got := fmt.Sprintf("%x", sha256.Sum256(dataFiles["./usr/lib/ventoy-linux-setup/"+parts[1]]))
		if got != parts[0] {
			t.Fatalf("SHA256SUMS mismatch for %s", parts[1])
		}
	}
}

type parsedRPMHeader struct {
	tags map[uint32]rpmParsedTag
	raw  []byte
}

type rpmParsedTag struct {
	typ   uint32
	count uint32
	data  []byte
}

func parseRPMHeader(t *testing.T, buf []byte, off int, expectRegion uint32) (*parsedRPMHeader, int) {
	t.Helper()
	if off+16 > len(buf) || !bytes.Equal(buf[off:off+8], []byte{0x8e, 0xad, 0xe8, 0x01, 0, 0, 0, 0}) {
		t.Fatalf("invalid RPM header magic at %d", off)
	}
	nindex := int(binary.BigEndian.Uint32(buf[off+8 : off+12]))
	hsize := int(binary.BigEndian.Uint32(buf[off+12 : off+16]))
	idxStart := off + 16
	storeStart := idxStart + nindex*16
	end := storeStart + hsize
	if end > len(buf) {
		t.Fatalf("truncated RPM header at %d", off)
	}
	tags := map[uint32]rpmParsedTag{}
	for i := 0; i < nindex; i++ {
		e := buf[idxStart+i*16 : idxStart+(i+1)*16]
		tag := binary.BigEndian.Uint32(e[0:4])
		typ := binary.BigEndian.Uint32(e[4:8])
		toff := int(binary.BigEndian.Uint32(e[8:12]))
		cnt := binary.BigEndian.Uint32(e[12:16])
		tags[tag] = rpmParsedTag{typ: typ, count: cnt, data: buf[storeStart+toff : end]}
	}
	reg, ok := tags[expectRegion]
	if !ok || reg.typ != rpmTypeBin || reg.count != 16 {
		t.Fatalf("missing immutable region tag %d", expectRegion)
	}
	negOff := int32(binary.BigEndian.Uint32(reg.data[8:12]))
	if negOff != -int32(nindex*16) {
		t.Fatalf("region trailer offset = %d, want %d", negOff, -int32(nindex*16))
	}
	return &parsedRPMHeader{tags: tags, raw: buf[off:end]}, end
}

func rpmString(t rpmParsedTag) string {
	i := bytes.IndexByte(t.data, 0)
	if i < 0 {
		return ""
	}
	return string(t.data[:i])
}

func rpmStringArray(t rpmParsedTag) []string {
	out := make([]string, 0, t.count)
	p := t.data
	for i := uint32(0); i < t.count; i++ {
		idx := bytes.IndexByte(p, 0)
		if idx < 0 {
			break
		}
		out = append(out, string(p[:idx]))
		p = p[idx+1:]
	}
	return out
}

func TestManualSetupRPMStructure(t *testing.T) {
	files := sampleManualSetupFiles(t, Version)
	rpm1, err := buildManualSetupRPM(files, Version)
	if err != nil {
		t.Fatal(err)
	}
	rpm2, err := buildManualSetupRPM(files, Version)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(rpm1, rpm2) {
		t.Fatal("RPM build is not deterministic")
	}
	if !bytes.Equal(rpm1[0:4], []byte{0xed, 0xab, 0xee, 0xdb}) || rpm1[4] != 3 || rpm1[5] != 0 {
		t.Fatal("invalid RPM lead magic/version")
	}
	sig, pos := parseRPMHeader(t, rpm1, 96, 62)
	if pad := (8 - ((pos - 96) % 8)) % 8; pad != 0 {
		pos += pad
	}
	main, payloadStart := parseRPMHeader(t, rpm1, pos, 63)
	payload := rpm1[payloadStart:]

	// Verify signature digests
	wantSHA1 := sha1.Sum(main.raw)
	if got := rpmString(sig.tags[269]); got != hex.EncodeToString(wantSHA1[:]) {
		t.Fatalf("header SHA1 mismatch: %s", got)
	}
	wantSHA256 := sha256.Sum256(main.raw)
	if got := rpmString(sig.tags[273]); got != hex.EncodeToString(wantSHA256[:]) {
		t.Fatalf("header SHA256 mismatch: %s", got)
	}
	md := md5.New()
	md.Write(main.raw)
	md.Write(payload)
	if !bytes.Equal(sig.tags[1004].data[:16], md.Sum(nil)) {
		t.Fatal("RPM MD5 signature mismatch")
	}

	// Verify essential binary RPM tags
	if rpmString(main.tags[1000]) != "ventoy-linux-setup" || rpmString(main.tags[1022]) != "noarch" {
		t.Fatalf("bad RPM name/arch: %q / %q", rpmString(main.tags[1000]), rpmString(main.tags[1022]))
	}
	if !strings.HasSuffix(rpmString(main.tags[1044]), ".src.rpm") {
		t.Fatalf("missing SOURCERPM tag (required for binary RPM): %q", rpmString(main.tags[1044]))
	}
	if rpmString(main.tags[5062]) != "utf-8" {
		t.Fatalf("ENCODING tag 5062 = %q", rpmString(main.tags[5062]))
	}
	if rpmString(main.tags[1125]) != "gzip" {
		t.Fatalf("PAYLOADCOMPRESSOR = %q, want gzip for EL7+ compatibility", rpmString(main.tags[1125]))
	}
	reqs := rpmStringArray(main.tags[1049])
	for _, r := range reqs {
		if strings.Contains(r, "python") || strings.Contains(r, "curl") || strings.Contains(r, "Zstd") {
			t.Fatalf("unexpected external RPM requirement: %v", reqs)
		}
	}
	if strings.Contains(manualSetupPkgVersion(Version), "~") {
		foundTilde := false
		for _, r := range reqs {
			if r == "rpmlib(TildeInVersions)" {
				foundTilde = true
			}
		}
		if !foundTilde {
			t.Fatalf("missing rpmlib(TildeInVersions) for ~ version: %v", reqs)
		}
	}
	// Verify postin/postinst is a pure 3A no-op and preun/prerm never touch ventoy-install-report.
	if strings.Contains(rpmString(main.tags[1025]), "ventoy-install-report") {
		t.Fatal("RPM preun must not touch ventoy-install-report units")
	}
	// Verify compressed and uncompressed payload digests
	gz, err := gzip.NewReader(bytes.NewReader(payload))
	if err != nil {
		t.Fatal(err)
	}
	cpioBytes, err := io.ReadAll(gz)
	if err != nil {
		t.Fatal(err)
	}
	gz.Close()
	if got := rpmStringArray(main.tags[5092])[0]; got != fmt.Sprintf("%x", sha256.Sum256(payload)) {
		t.Fatalf("PAYLOADDIGEST mismatch: %s", got)
	}
	if got := rpmStringArray(main.tags[5097])[0]; got != fmt.Sprintf("%x", sha256.Sum256(cpioBytes)) {
		t.Fatalf("PAYLOADDIGESTALT mismatch: %s", got)
	}
	// Verify no system directories are owned in DIRNAMES + BASENAMES.
	dirs := rpmStringArray(main.tags[1118])
	bases := rpmStringArray(main.tags[1117])
	modes := main.tags[1030].data
	forbiddenOwnedDirs := map[string]bool{
		"/": true, "/usr": true, "/usr/bin": true, "/usr/lib": true, "/usr/share": true,
		"/usr/share/bash-completion": true, "/usr/share/bash-completion/completions": true,
		"/etc": true, "/etc/profile.d": true,
	}
	for i, base := range bases {
		dirIdx := binary.BigEndian.Uint32(main.tags[1116].data[i*4 : (i+1)*4])
		full := dirs[dirIdx] + base
		mode := binary.BigEndian.Uint16(modes[i*2 : (i+1)*2])
		if mode&0170000 == 0040000 && forbiddenOwnedDirs[full] {
			t.Fatalf("RPM must not own system directory %s", full)
		}
	}
	if !bytes.Contains(cpioBytes, []byte("TRAILER!!!\x00")) {
		t.Fatal("CPIO archive missing TRAILER!!!")
	}
}

func TestManualSetupPackageHTTPAndSoftwareExclusion(t *testing.T) {
	s, e := pxeFixture(t, "ubuntu-22.04")
	s.config.SoftwareDir = t.TempDir()
	files := sampleManualSetupFiles(t, Version)
	bundle, err := packManualSetup(files)
	if err != nil {
		t.Fatal(err)
	}
	s.manualBundle = bundle
	s.manualFiles = files
	run := manualSetupLauncher(bundle)
	expectedRun := fmt.Sprintf("%x", sha256.Sum256(run))

	// Admin download endpoints for DEB and RPM
	mustCode(t, request(s, "GET", "/api/linux-manual-setup?format=deb", "", nil), http.StatusUnauthorized)
	mustCode(t, request(s, "GET", "/api/linux-manual-setup?format=rpm", "", nil), http.StatusUnauthorized)
	debW := request(s, "GET", "/api/linux-manual-setup?format=deb", s.admin, nil)
	mustCode(t, debW, http.StatusOK)
	if debW.Header().Get("Content-Type") != "application/vnd.debian.binary-package" ||
		!strings.Contains(debW.Header().Get("Content-Disposition"), manualSetupDebFilename(Version)) {
		t.Fatalf("bad DEB headers: %v", debW.Header())
	}
	debSHA := fmt.Sprintf("%x", sha256.Sum256(debW.Body.Bytes()))
	if debW.Header().Get("X-Content-SHA256") != debSHA {
		t.Fatal("DEB X-Content-SHA256 mismatch")
	}

	rpmW := request(s, "GET", "/api/linux-manual-setup?format=rpm", s.admin, nil)
	mustCode(t, rpmW, http.StatusOK)
	if rpmW.Header().Get("Content-Type") != "application/x-rpm" ||
		!strings.Contains(rpmW.Header().Get("Content-Disposition"), manualSetupRpmFilename(Version)) {
		t.Fatalf("bad RPM headers: %v", rpmW.Header())
	}
	rpmSHA := fmt.Sprintf("%x", sha256.Sum256(rpmW.Body.Bytes()))
	if rpmW.Header().Get("X-Content-SHA256") != rpmSHA {
		t.Fatal("RPM X-Content-SHA256 mismatch")
	}

	// Node software capability endpoints
	relW := request(s, "GET", "/software/v1/setup-release", s.softwareToken(), nil)
	mustCode(t, relW, http.StatusOK)
	var rel map[string]any
	if err := json.Unmarshal(relW.Body.Bytes(), &rel); err != nil {
		t.Fatal(err)
	}
	pkgs := rel["packages"].(map[string]any)
	if pkgs["deb"].(map[string]any)["sha256"] != debSHA || pkgs["rpm"].(map[string]any)["sha256"] != rpmSHA {
		t.Fatalf("setup-release package digests mismatch: %v", pkgs)
	}
	dlDeb := request(s, "GET", "/software/v1/setup-release/download?format=deb", s.softwareToken(), nil)
	mustCode(t, dlDeb, http.StatusOK)
	if !bytes.Equal(dlDeb.Body.Bytes(), debW.Body.Bytes()) {
		t.Fatal("software deb download differs from admin deb download")
	}
	dlRpm := request(s, "GET", "/software/v1/setup-release/download?format=rpm", s.softwareToken(), nil)
	mustCode(t, dlRpm, http.StatusOK)
	if !bytes.Equal(dlRpm.Body.Bytes(), rpmW.Body.Bytes()) {
		t.Fatal("software rpm download differs from admin rpm download")
	}
	mustCode(t, request(s, "GET", "/software/v1/setup-release/download?format=zip", s.softwareToken(), nil), http.StatusBadRequest)

	// Audit checks .deb and .rpm in SoftwareDir (no legacy .run) and per-OS native package SHA256 on PXE entries.
	// A DEB profile with the legacy .run SHA-256 (or an RPM SHA-256) must FAIL audit.
	os.WriteFile(filepath.Join(s.config.SoftwareDir, "ventoy-linux-setup.deb"), debW.Body.Bytes(), 0640)
	os.WriteFile(filepath.Join(s.config.SoftwareDir, "ventoy-linux-setup.rpm"), rpmW.Body.Bytes(), 0640)
	for _, badSHA := range []string{expectedRun, rpmSHA} {
		s.store.update(func(st *State) error {
			p := findPXEEntry(st, e.ID).Preparation
			p.Release = Version
			p.SetupSHA256 = badSHA
			return nil
		})
		auditBad := request(s, "POST", "/api/operations/audit", s.admin, nil)
		mustCode(t, auditBad, http.StatusOK)
		var ab map[string]any
		json.Unmarshal(auditBad.Body.Bytes(), &ab)
		entries := ab["entries"].([]any)
		if entries[0].(map[string]any)["passed"] != false {
			t.Fatalf("expected audit entry to fail for wrong SetupSHA256 %s: %v", badSHA, ab)
		}
	}
	s.store.update(func(st *State) error {
		p := findPXEEntry(st, e.ID).Preparation
		p.Release = Version
		p.SetupSHA256 = debSHA
		return nil
	})
	os.Remove(filepath.Join(s.config.SoftwareDir, "ventoy-linux-setup.deb"))
	os.Remove(filepath.Join(s.config.SoftwareDir, "ventoy-linux-setup.rpm"))
	auditMissing := request(s, "POST", "/api/operations/audit", s.admin, nil)
	mustCode(t, auditMissing, http.StatusOK)
	var am map[string]any
	json.Unmarshal(auditMissing.Body.Bytes(), &am)
	if _, hasLegacy := am["tools_setup_matches"]; hasLegacy || am["tools_deb_matches"] != false || am["tools_rpm_matches"] != false {
		t.Fatalf("expected missing deb/rpm audit false without legacy tools_setup_matches: %v", am)
	}
	os.WriteFile(filepath.Join(s.config.SoftwareDir, "ventoy-linux-setup.deb"), debW.Body.Bytes(), 0640)
	os.WriteFile(filepath.Join(s.config.SoftwareDir, "ventoy-linux-setup.rpm"), rpmW.Body.Bytes(), 0640)
	auditOK := request(s, "POST", "/api/operations/audit", s.admin, nil)
	mustCode(t, auditOK, http.StatusOK)
	var aok map[string]any
	json.Unmarshal(auditOK.Body.Bytes(), &aok)
	entriesOK := aok["entries"].([]any)
	if _, hasLegacy := aok["tools_setup_matches"]; hasLegacy || aok["tools_deb_matches"] != true || aok["tools_rpm_matches"] != true || entriesOK[0].(map[string]any)["passed"] != true {
		t.Fatalf("expected all tools setup deb/rpm artifacts and entry audit to pass: %v", aok)
	}

	// Setup packages/archives/bare binaries placed in tools/ must NEVER leak into ordinary software groups/manifests.
	for _, extra := range []string{
		manualSetupDebFilename(Version),
		manualSetupRpmFilename(Version),
		"ventoy-linux-setup.deb.sha256",
		"ventoy-linux-setup.tar.gz",
		"ventoy-linux-setup",
	} {
		os.WriteFile(filepath.Join(s.config.SoftwareDir, extra), []byte("setup artifact"), 0640)
	}
	nestedDir := filepath.Join(s.config.SoftwareDir, "ubuntu/22.04/amd64/default")
	os.MkdirAll(nestedDir, 0700)
	os.WriteFile(filepath.Join(nestedDir, manualSetupDebFilename(Version)), []byte("nested setup deb"), 0640)
	os.WriteFile(filepath.Join(nestedDir, "fyhoc_1.0_amd64.deb"), []byte("app"), 0640)
	for _, url := range []string{
		"/software/v1/manifest?os=ubuntu&version=22.04&arch=amd64",
		"/software/v1/manifest?os=rocky&version=9.2&arch=x86_64",
	} {
		mw := request(s, "GET", url, s.softwareToken(), nil)
		mustCode(t, mw, http.StatusOK)
		if strings.Contains(mw.Body.String(), "ventoy-linux-setup") {
			t.Fatalf("setup package leaked into ordinary software manifest (%s): %s", url, mw.Body.String())
		}
	}
	ov := request(s, "GET", "/api/software", s.admin, nil)
	mustCode(t, ov, http.StatusOK)
	var ovData map[string]any
	json.Unmarshal(ov.Body.Bytes(), &ovData)
	for _, key := range []string{"flat_files", "archive_files", "copy_files", "groups"} {
		b, _ := json.Marshal(ovData[key])
		if strings.Contains(string(b), "ventoy-linux-setup") {
			t.Fatalf("setup package leaked into /api/software %s: %s", key, b)
		}
	}
	mustCode(t, request(s, "GET", "/software/v1/package?path=ventoy-linux-setup.deb&sha256="+debSHA, s.softwareToken(), nil), http.StatusBadRequest)
	mustCode(t, request(s, "GET", "/software/v1/package?path=ventoy-linux-setup.tar.gz&sha256="+debSHA, s.softwareToken(), nil), http.StatusBadRequest)
}

// TestManualSetupExportNativePackages emits real v1 & v2 DEB/RPM packages when
// VENTOY_PKG_TEST_OUTPUT is set, for native dpkg/rpm verification in containers.
func TestManualSetupExportNativePackages(t *testing.T) {
	outDir := os.Getenv("VENTOY_PKG_TEST_OUTPUT")
	if outDir == "" {
		t.Skip("set VENTOY_PKG_TEST_OUTPUT to export native package fixtures")
	}
	if err := os.MkdirAll(outDir, 0755); err != nil {
		t.Fatal(err)
	}
	for _, item := range []struct {
		prefix, ver string
	}{
		{"v1", "0.3.0-alpha.76"},
		{"v2", Version},
	} {
		files := sampleManualSetupFiles(t, item.ver)
		deb, err := buildManualSetupDEB(files, item.ver)
		if err != nil {
			t.Fatal(err)
		}
		rpm, err := buildManualSetupRPM(files, item.ver)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(outDir, "ventoy-linux-setup-"+item.prefix+".deb"), deb, 0644); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(outDir, "ventoy-linux-setup-"+item.prefix+".rpm"), rpm, 0644); err != nil {
			t.Fatal(err)
		}
	}
}
