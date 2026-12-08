package center

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func softwareFixture(t *testing.T) *Server {
	t.Helper()
	s := fixture(t)
	s.config.SoftwareDir = t.TempDir()
	return s
}
func addSoftware(t *testing.T, s *Server, name, data string) {
	t.Helper()
	dest := filepath.Join(s.config.SoftwareDir, filepath.FromSlash(name))
	if err := os.MkdirAll(filepath.Dir(dest), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dest, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
}

func TestSoftwarePrivateFilesExcludedFromAllViews(t *testing.T) {
	s := softwareFixture(t)
	privateDir := t.TempDir()
	body := []byte("synthetic fixture")
	restricted := filepath.Join(privateDir, "configuration")
	if err := os.WriteFile(restricted, body, 0600); err != nil {
		t.Fatal(err)
	}
	s.config.FYHOCUnlockPasswordFile = restricted
	aliases := []string{"alias.txt", "alias.zip", "alias_1_amd64.deb", "ubuntu/24.04/amd64/default/alias.deb"}
	for _, name := range aliases {
		path := filepath.Join(s.config.SoftwareDir, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.Link(restricted, path); err != nil {
			t.Skipf("filesystem cannot create hard links: %v", err)
		}
	}
	addSoftware(t, s, "public.txt", "public fixture")
	for _, view := range []struct{ url, token string }{
		{"/api/software", s.admin}, {"/software/v1/manifest?os=ubuntu&version=24.04&arch=amd64", s.softwareToken()},
	} {
		w := request(s, "GET", view.url, view.token, nil)
		mustCode(t, w, 200)
		if strings.Contains(w.Body.String(), "alias") || !strings.Contains(w.Body.String(), "public.txt") {
			t.Fatal("incorrect filtering of private file identities")
		}
	}
	for _, name := range aliases {
		url := fmt.Sprintf("/software/v1/package?path=%s&sha256=%x", name, sha256.Sum256(body))
		mustCode(t, request(s, "GET", url, s.softwareToken(), nil), 404)
	}
}

func TestSoftwarePrivateDirectoryAlias(t *testing.T) {
	s := softwareFixture(t)
	alias := filepath.Join(t.TempDir(), "alias")
	if err := os.Symlink(s.config.SoftwareDir, alias); err != nil {
		t.Skipf("filesystem cannot create directory symlinks: %v", err)
	}
	name := "sample.txt"
	s.config.FYHOCUnlockPasswordFile = filepath.Join(alias, name)
	if nodeJoinFileOutsideSoftware(s.config.FYHOCUnlockPasswordFile, s.config.SoftwareDir) {
		t.Fatal("accepted a private file beneath a directory alias before provisioning")
	}
	addSoftware(t, s, name, "synthetic")
	w := request(s, "GET", "/software/v1/manifest?os=ubuntu&version=24.04&arch=amd64", s.softwareToken(), nil)
	mustCode(t, w, 200)
	if strings.Contains(w.Body.String(), name) {
		t.Fatal("accepted a private file through a directory alias")
	}
	mustCode(t, request(s, "GET", "/software/v1/fyhoc-unlock", s.softwareToken(), nil), 503)
}

func TestSoftwareIsolationAndSelection(t *testing.T) {
	s := softwareFixture(t)
	addSoftware(t, s, "ubuntu/22.04/amd64/default/app.deb", "deb fixture")
	addSoftware(t, s, "ubuntu/24.04/amd64/default/app.deb", "different release")
	addSoftware(t, s, "centos/7/x86_64/default/app.rpm", "rpm fixture")
	addSoftware(t, s, "unclassified bad.deb", "not published")
	endpoint := "/software/v1/manifest?os=ubuntu&version=22.04&arch=amd64"
	for _, token := range []string{"", s.admin, "incorrect"} {
		mustCode(t, request(s, "GET", endpoint, token, nil), 401)
	}
	mustCode(t, request(s, "GET", "/api/overview", s.softwareToken(), nil), 401)
	mustCode(t, request(s, "GET", "/api/software", s.softwareToken(), nil), 401)
	w := request(s, "GET", endpoint, s.softwareToken(), nil)
	mustCode(t, w, 200)
	var m struct {
		Group SoftwareGroup `json:"group"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &m); err != nil {
		t.Fatal(err)
	}
	if m.Group.ID != "ubuntu/22.04/amd64/default" || len(m.Group.Files) != 1 || len(m.Group.Files[0].SHA256) != 64 {
		t.Fatal(w.Body.String())
	}
	file := m.Group.Files[0]
	url := "/software/v1/package?path=" + file.Path + "&sha256=" + file.SHA256
	download := request(s, "GET", url, s.softwareToken(), nil)
	mustCode(t, download, 200)
	if download.Body.String() != "deb fixture" {
		t.Fatal("wrong bytes")
	}
	addSoftware(t, s, file.Path, "changed contents")
	mustCode(t, request(s, "GET", url, s.softwareToken(), nil), 409)
	missing := request(s, "GET", "/software/v1/manifest?os=ubuntu&version=22.10&arch=amd64", s.softwareToken(), nil)
	mustCode(t, missing, 200)
	if !strings.Contains(missing.Body.String(), `"group":null`) {
		t.Fatal("borrowed another release")
	}
	w = request(s, "GET", "/software/v1/manifest?os=centos&version=7.9&arch=x86_64", s.softwareToken(), nil)
	mustCode(t, w, 200)
	if !strings.Contains(w.Body.String(), `centos/7/x86_64/default`) {
		t.Fatal("missing major fallback")
	}
	for _, path := range []string{"../../secret.deb", "ubuntu/22.04/amd64/default/../../secret.deb", "ubuntu/22.04/amd64/default/secret.rpm"} {
		mustCode(t, request(s, "GET", "/software/v1/package?path="+path+"&sha256="+file.SHA256, s.softwareToken(), nil), 400)
	}
	overview := request(s, "GET", "/api/software", s.admin, nil)
	mustCode(t, overview, 200)
	if !strings.Contains(overview.Body.String(), "unclassified bad.deb") {
		t.Fatal("unclassified file not reported")
	}
	addSoftware(t, s, "ubuntu/22.04/amd64/default/wrong.rpm", "wrong type")
	mustCode(t, request(s, "GET", endpoint, s.softwareToken(), nil), 409)
}

func TestSoftwareClientCredentialScope(t *testing.T) {
	s := softwareFixture(t)
	files := map[string][]byte{}
	s.addSoftwareClient(files)
	var c map[string]any
	if err := json.Unmarshal(files["software-client.json"], &c); err != nil {
		t.Fatal(err)
	}
	if c["token"] == s.admin || c["token"] != s.softwareToken() || c["enabled"] != true {
		t.Fatal("invalid client settings")
	}
	for _, b := range files {
		if strings.Contains(string(b), s.admin) {
			t.Fatal("admin token leaked")
		}
	}
	old := s.softwareToken()
	s.admin = strings.Repeat("b", 64)
	if old == s.softwareToken() {
		t.Fatal("credential did not rotate")
	}
	s.config.SoftwareDir = ""
	s.addSoftwareClient(files)
	if strings.Contains(string(files["software-client.json"]), "token") {
		t.Fatal("disabled client contains credential")
	}
}

func TestSoftwareFlatDefaultAndExplicitCompatibility(t *testing.T) {
	s := softwareFixture(t)
	s.config.SoftwareRPMMinEL = map[string]int{"fyhocsys-node": 8}
	names := []string{"fyhoc_1_amd64.deb", "fyhocsys-node_1_amd64.deb", "sckoct-fyh_1_amd64.deb", "fyhoc-1.x86_64.rpm", "fyhocsys-node-1.el8.x86_64.rpm", "sckoct-fyh-1.el8.x86_64.rpm", "sckoct-fyh-1.el9.x86_64.rpm", "sckoct-fyh-1.el10.x86_64.rpm"}
	for _, name := range names {
		addSoftware(t, s, name, "package "+name)
	}
	for _, tc := range []struct {
		id, version, arch string
		count             int
	}{{"ubuntu", "22.04", "amd64", 3}, {"debian", "12", "amd64", 3}, {"centos", "7", "x86_64", 1}, {"rocky", "8.10", "x86_64", 3}, {"rocky", "9.2", "x86_64", 3}, {"almalinux", "10", "x86_64", 3}, {"ubuntu", "22.04", "arm64", 0}} {
		w := request(s, "GET", "/software/v1/manifest?os="+tc.id+"&version="+tc.version+"&arch="+tc.arch, s.softwareToken(), nil)
		mustCode(t, w, 200)
		var m struct {
			Group *SoftwareGroup `json:"group"`
		}
		if err := json.Unmarshal(w.Body.Bytes(), &m); err != nil {
			t.Fatal(err)
		}
		if tc.count == 0 {
			if m.Group != nil {
				t.Fatal("wrong architecture selected")
			}
			continue
		}
		if m.Group == nil || len(m.Group.Files) != tc.count {
			t.Fatal(w.Body.String())
		}
		if tc.id == "rocky" && tc.version == "9.2" {
			if !strings.Contains(w.Body.String(), "fyhocsys-node-1.el8") || strings.Contains(w.Body.String(), "sckoct-fyh-1.el8") {
				t.Fatal("cross-EL rule leaked to a different package")
			}
		}
		file := m.Group.Files[0]
		mustCode(t, request(s, "GET", "/software/v1/package?path="+file.Path+"&sha256="+file.SHA256, s.softwareToken(), nil), 200)
	}
}

func TestSoftwareSymlinkEscape(t *testing.T) {
	s := softwareFixture(t)
	outside := filepath.Join(t.TempDir(), "secret.deb")
	os.WriteFile(outside, []byte("secret"), 0600)
	dir := filepath.Join(s.config.SoftwareDir, "ubuntu/22.04/amd64/default")
	os.MkdirAll(dir, 0700)
	if err := os.Symlink(outside, filepath.Join(dir, "secret.deb")); err != nil {
		t.Skip("symlink unavailable")
	}
	mustCode(t, request(s, "GET", "/software/v1/manifest?os=ubuntu&version=22.04&arch=amd64", s.softwareToken(), nil), 409)
	mustCode(t, request(s, "GET", "/software/v1/package?path=ubuntu/22.04/amd64/default/secret.deb&sha256="+strings.Repeat("0", 64), s.softwareToken(), nil), 404)
}

func TestSoftwareArchivesAreSeparateFromPackages(t *testing.T) {
	s := softwareFixture(t)
	archives := []string{"exanic-software.zip", "ipmitool-1.8.19.tar.gz", "onload-8.1.3.40.tgz"}
	for _, name := range archives {
		addSoftware(t, s, name, "archive bytes")
	}
	addSoftware(t, s, "incomplete.tar.gz.part", "not yet published")
	addSoftware(t, s, "other.gz", "not an archive")
	addSoftware(t, s, "app_1_amd64.deb", "deb fixture")
	for _, target := range []string{"os=ubuntu&version=24.04&arch=amd64", "os=rocky&version=8.10&arch=x86_64"} {
		w := request(s, "GET", "/software/v1/manifest?"+target, s.softwareToken(), nil)
		mustCode(t, w, 200)
		var m struct {
			Group    *SoftwareGroup `json:"group"`
			Archives []SoftwareFile `json:"archives"`
		}
		if err := json.Unmarshal(w.Body.Bytes(), &m); err != nil {
			t.Fatal(err)
		}
		if len(m.Archives) != len(archives) {
			t.Fatal(w.Body.String())
		}
		for i, name := range archives {
			if m.Archives[i].Path != name {
				t.Fatal("archive missing from manifest", name)
			}
		}
		if strings.Contains(target, "ubuntu") {
			if m.Group == nil || len(m.Group.Files) != 1 || !strings.HasSuffix(m.Group.Files[0].Path, ".deb") {
				t.Fatal("archive was mixed into installable packages")
			}
		} else if m.Group != nil {
			t.Fatal("archive-only target must not pretend to have installable packages")
		}
		for _, file := range m.Archives {
			url := "/software/v1/package?path=" + file.Path + "&sha256=" + file.SHA256
			mustCode(t, request(s, "GET", url, "", nil), 401)
			download := request(s, "GET", url, s.softwareToken(), nil)
			mustCode(t, download, 200)
			if download.Body.String() != "archive bytes" {
				t.Fatal("archive changed during transfer")
			}
			addSoftware(t, s, file.Path, "replacement")
			mustCode(t, request(s, "GET", url, s.softwareToken(), nil), 409)
			addSoftware(t, s, file.Path, "archive bytes")
		}
	}
	overview := request(s, "GET", "/api/software", s.admin, nil)
	mustCode(t, overview, 200)
	if !strings.Contains(overview.Body.String(), `"archive_files":[{"path":"exanic-software.zip"`) {
		t.Fatal("archive missing from management view")
	}
	for _, path := range []string{"../secret.tar.gz", "../secret.tgz", "../secret.zip", "nested/archive.tar.gz", "nested/archive.tgz", "nested/archive.zip", "incomplete.tar.gz.part", "incomplete.tgz.part", "incomplete.zip.part", "archive.zip%0A"} {
		mustCode(t, request(s, "GET", "/software/v1/package?path="+path+"&sha256="+strings.Repeat("0", 64), s.softwareToken(), nil), 400)
	}
	outside := filepath.Join(t.TempDir(), "private.tar.gz")
	if err := os.WriteFile(outside, []byte("private"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(s.config.SoftwareDir, "escape.tar.gz")); err == nil {
		mustCode(t, request(s, "GET", "/software/v1/manifest?os=ubuntu&version=24.04&arch=amd64", s.softwareToken(), nil), 409)
		mustCode(t, request(s, "GET", "/software/v1/package?path=escape.tar.gz&sha256="+strings.Repeat("0", 64), s.softwareToken(), nil), 404)
	}
}

func TestSoftwareCopyFilesAndLegacyManifest(t *testing.T) {
	s := softwareFixture(t)
	names := []string{"centos_opt_static", "driver.tar.xz", "ubuntu-optimize.sh.x"}
	for _, name := range names {
		addSoftware(t, s, name, "copy only; do not execute")
	}
	addSoftware(t, s, "onload.tgz", "archive")
	addSoftware(t, s, "app_1_amd64.deb", "deb")
	ignored := []string{".hidden", "tool.part", "tool.partial", "tool.tmp", "tool.download", "tool.crdownload", "tool.swp", "tool.bak", "tool~", "ventoy-linux-setup.run", "ventoy-linux-setup.run.sha256"}
	for _, name := range ignored {
		addSoftware(t, s, name, "not published")
	}
	addSoftware(t, s, "extra/nested-tool", "not published")
	endpoint := "/software/v1/manifest?os=ubuntu&version=22.04&arch=amd64"
	w := request(s, "GET", endpoint, s.softwareToken(), nil)
	mustCode(t, w, 200)
	var m struct {
		Group    SoftwareGroup  `json:"group"`
		Archives []SoftwareFile `json:"archives"`
		Copies   []SoftwareFile `json:"copy_files"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &m); err != nil {
		t.Fatal(err)
	}
	if len(m.Copies) != len(names) || len(m.Archives) != 1 || len(m.Group.Files) != 1 {
		t.Fatal("legacy archive/package lists must remain unchanged", w.Body.String())
	}
	for i, file := range m.Copies {
		if file.Path != names[i] {
			t.Fatal("unexpected copy file", file.Path)
		}
		url := "/software/v1/package?path=" + file.Path + "&sha256=" + file.SHA256
		mustCode(t, request(s, "GET", url, "", nil), 401)
		download := request(s, "GET", url, s.softwareToken(), nil)
		mustCode(t, download, 200)
		if download.Body.String() != "copy only; do not execute" {
			t.Fatal("file changed in transfer")
		}
		addSoftware(t, s, file.Path, "new file")
		mustCode(t, request(s, "GET", url, s.softwareToken(), nil), 409)
	}
	for _, name := range append(ignored, "../secret", "extra/nested-tool", "tool%0A", "tool%5Cother") {
		mustCode(t, request(s, "GET", "/software/v1/package?path="+name+"&sha256="+strings.Repeat("0", 64), s.softwareToken(), nil), 400)
	}
	overview := request(s, "GET", "/api/software", s.admin, nil)
	mustCode(t, overview, 200)
	if !strings.Contains(overview.Body.String(), `"copy_files":[{"path":"centos_opt_static"`) {
		t.Fatal("raw tools missing from overview")
	}
	// A symlink cannot turn an excluded setup into a published raw tool.
	if err := os.Symlink(filepath.Join(s.config.SoftwareDir, "ventoy-linux-setup.run"), filepath.Join(s.config.SoftwareDir, "alias")); err == nil {
		mustCode(t, request(s, "GET", endpoint, s.softwareToken(), nil), 409)
		mustCode(t, request(s, "GET", "/software/v1/package?path=alias&sha256="+strings.Repeat("0", 64), s.softwareToken(), nil), 404)
	}
}
