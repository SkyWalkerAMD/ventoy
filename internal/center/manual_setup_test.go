package center

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// Exercise the actual launcher and installer argument parsers together, stopping
// before either can extract files or change the test host's configuration.
func TestManualSetupDefaultAction(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("requires Linux /bin/bash")
	}
	launcher := strings.ReplaceAll(manualLauncher, "\r\n", "\n")
	installerBytes, err := manualAssets.ReadFile("assets/manual/install.sh")
	if err != nil {
		t.Fatal(err)
	}
	installer := strings.ReplaceAll(string(installerBytes), "\r\n", "\n")
	cut := func(source string) string {
		i := strings.Index(source, "\n[[ $EUID == 0")
		if i < 0 {
			t.Fatal("missing privilege boundary")
		}
		return source[:i] + "\n"
	}
	root := t.TempDir()
	installPath := filepath.Join(root, "install.sh")
	if err := os.WriteFile(installPath, []byte(cut(installer)+`printf '%s|%s|%s|%s\n' "$mode" "$name" "$offline" "$keep_passwords"`+"\n"), 0700); err != nil {
		t.Fatal(err)
	}
	launchPath := filepath.Join(root, "ventoy-linux-setup.run")
	if err := os.WriteFile(launchPath, []byte(cut(launcher)+"exec /bin/bash \"$DISPATCH_INSTALLER\" \"$@\"\n"), 0700); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name string
		args []string
		want string
		ok   bool
	}{
		{"default-full", nil, "--apply||0|0", true},
		{"legacy-full", []string{"--apply"}, "--apply||0|0", true},
		{"default-options", []string{"--hostname", "node01", "--offline", "--keep-passwords"}, "--apply|node01|1|1", true},
		{"software-only", []string{"--software"}, "--software||0|0", true},
		{"check-only", []string{"--check"}, "--check||0|0", true},
		{"restore-user-login", []string{"--restore-user-login"}, "--restore-user-login||0|0", true},
		{"restore-selected-user", []string{"--restore-user-login", "--login-user", "alice"}, "--restore-user-login||0|0", true},
		{"check-login", []string{"--check-login"}, "--check-login||0|0", true},
		{"restore-no-hostname", []string{"--restore-user-login", "--hostname", "node01"}, "", false},
		{"restore-no-offline", []string{"--restore-user-login", "--offline"}, "", false},
		{"login-user-no-full-setup", []string{"--login-user", "alice"}, "", false},
		{"login-user-no-check", []string{"--check-login", "--login-user", "alice"}, "", false},
		{"list-only", []string{"--list-software"}, "--list-software||0|0", true},
		{"check-software-only", []string{"--check-software"}, "--check-software||0|0", true},
		{"unknown-option", []string{"--unknown"}, "", false},
		{"missing-hostname", []string{"--hostname"}, "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cmd := exec.Command(launchPath, tc.args...)
			cmd.Env = append(os.Environ(), "DISPATCH_INSTALLER="+installPath)
			output, err := cmd.CombinedOutput()
			if (err == nil) != tc.ok || (tc.ok && strings.TrimSpace(string(output)) != tc.want) {
				t.Fatalf("dispatch: err=%v output=%q want=%q", err, output, tc.want)
			}
		})
	}
}

func TestManualSetupCredentialModes(t *testing.T) {
	private := []string{"software-client.json", "support-curl.conf", "support-wget.conf"}
	files := map[string][]byte{}
	for _, name := range private {
		files[name] = []byte("fixture")
	}
	bundle, err := packManualSetup(files)
	if err != nil {
		t.Fatal(err)
	}
	z, err := gzip.NewReader(bytes.NewReader(bundle))
	if err != nil {
		t.Fatal(err)
	}
	defer z.Close()
	tr := tar.NewReader(z)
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
	}
	for _, name := range private {
		if mode := modes["ventoy-manual-setup/"+name]; mode != 0600 {
			t.Fatalf("%s: archive mode %o, want 0600", name, mode)
		}
	}
	if runtime.GOOS == "linux" {
		dest := t.TempDir()
		cmd := exec.Command("tar", "-xz", "-C", dest)
		cmd.Stdin = bytes.NewReader(bundle)
		if output, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("extract setup: %v: %s", err, output)
		}
		for _, name := range private {
			st, err := os.Stat(filepath.Join(dest, "ventoy-manual-setup", name))
			if err != nil {
				t.Fatal(err)
			}
			if st.Mode().Perm() != 0600 {
				t.Errorf("%s: extracted mode %o, want 0600", name, st.Mode().Perm())
			}
		}
	}
}

func TestManualSetupDownload(t *testing.T) {
	s := fixture(t)
	mustCode(t, request(s, "GET", "/api/linux-manual-setup", "", nil), http.StatusUnauthorized)
	mustCode(t, request(s, "GET", "/api/linux-manual-setup?format=injection&pkg=zip", s.admin, nil), http.StatusBadRequest)
	mustCode(t, request(s, "GET", "/api/linux-manual-setup?format=injection&iso=custom-unknown.iso", s.admin, nil), http.StatusBadRequest)
	mustCode(t, request(s, "GET", "/api/linux-manual-setup?format=injection&iso=Windows11.iso", s.admin, nil), http.StatusBadRequest)
	mustCode(t, request(s, "GET", "/api/linux-manual-setup?format=injection&pkg=deb&iso=Rocky-9.4-x86_64-dvd.iso", s.admin, nil), http.StatusBadRequest)
	mustCode(t, request(s, "GET", "/api/linux-manual-setup", s.admin, nil), http.StatusConflict)
	if err := os.WriteFile(filepath.Join(s.config.PackageDir, e610ArchiveName), []byte("corrupt archive"), 0600); err != nil {
		t.Fatal(err)
	}
	mustCode(t, request(s, "GET", "/api/linux-manual-setup", s.admin, nil), http.StatusInternalServerError)
	// Release packaging supplies the real pinned archive. Running locally without
	// the archive still exercises the authentication, missing and corrupt cases.
	if source := os.Getenv("VENTOY_E610_ARCHIVE"); source != "" {
		b, err := os.ReadFile(source)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(s.config.PackageDir, e610ArchiveName), b, 0600); err != nil {
			t.Fatal(err)
		}
		w := request(s, "GET", "/api/linux-manual-setup", s.admin, nil)
		mustCode(t, w, http.StatusOK)
		if w.Header().Get("X-Content-SHA256") != fmt.Sprintf("%x", sha256.Sum256(w.Body.Bytes())) {
			t.Fatal("download checksum mismatch")
		}
		z, err := gzip.NewReader(bytes.NewReader(w.Body.Bytes()))
		if err != nil {
			t.Fatal(err)
		}
		defer z.Close()
		files := map[string][]byte{}
		tr := tar.NewReader(z)
		for {
			h, err := tr.Next()
			if err == io.EOF {
				break
			}
			if err != nil {
				t.Fatal(err)
			}
			if strings.Contains(h.Name, "__pycache__") || strings.HasSuffix(h.Name, ".pyc") {
				t.Fatal("development bytecode in download", h.Name)
			}
			content, err := io.ReadAll(tr)
			if err != nil {
				t.Fatal(err)
			}
			if bytes.Contains(content, []byte(s.admin)) {
				t.Fatal("administrator token in download")
			}
			files[strings.TrimPrefix(h.Name, "ventoy-manual-setup/")] = content
		}
		for _, name := range []string{"install.sh", "manual-ssh.sh", "manual-network.sh", "e610-driver.sh", "e610-install-template.sh", "safe-server-init.sh", "safe-server-init-file.sh", "linux-update-policy.sh", "ventoy-manual-init.service", "SHA256SUMS", "e610/install.sh", "e610/targets.tsv"} {
			if len(files[name]) == 0 {
				t.Fatal("missing component", name)
			}
		}
		for _, line := range strings.Split(strings.TrimSpace(string(files["SHA256SUMS"])), "\n") {
			parts := strings.SplitN(line, "  ", 2)
			if len(parts) != 2 || fmt.Sprintf("%x", sha256.Sum256(files[parts[1]])) != parts[0] {
				t.Fatal("bad package member checksum", line)
			}
		}
		// Preserve the complete r4 vendor tree, including the nested r3/r2
		// dispatchers and their original checksums/rollback payloads.
		vendorZip, err := gzip.NewReader(bytes.NewReader(b))
		if err != nil {
			t.Fatal(err)
		}
		defer vendorZip.Close()
		vendor := tar.NewReader(vendorZip)
		for {
			h, err := vendor.Next()
			if err == io.EOF {
				break
			}
			if err != nil {
				t.Fatal(err)
			}
			if h.Typeflag == tar.TypeDir {
				continue
			}
			want, err := io.ReadAll(vendor)
			name := "e610/" + strings.TrimPrefix(h.Name, e610ArchiveRoot+"/")
			if err != nil || !bytes.Equal(files[name], want) {
				t.Fatal("vendor component changed or missing", h.Name, err)
			}
		}
		rows := strings.Split(strings.TrimSpace(string(files["e610/targets.tsv"])), "\n")
		if len(rows) != 93 {
			t.Fatalf("r4 exact-kernel coverage: got %d, want 93", len(rows))
		}
		for _, row := range rows {
			fields := strings.Split(row, "\t")
			if len(fields) != 5 {
				t.Fatal("invalid offline target", row)
			}
			if fields[3] != "native" && len(files["e610/"+fields[4]+"/install.sh"]) == 0 {
				t.Fatal("missing nested target dispatcher", row)
			}
		}
		if out := os.Getenv("VENTOY_MANUAL_OUTPUT"); out != "" {
			if err := os.WriteFile(out, w.Body.Bytes(), 0600); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(strings.TrimSuffix(out, ".tar.gz")+".run", manualSetupLauncher(w.Body.Bytes()), 0600); err != nil {
				t.Fatal(err)
			}
		}
		run := request(s, "GET", "/api/linux-manual-setup?format=run", s.admin, nil)
		mustCode(t, run, http.StatusOK)
		if !bytes.Equal(run.Body.Bytes(), manualSetupLauncher(w.Body.Bytes())) || !strings.Contains(run.Header().Get("Content-Disposition"), ".run") {
			t.Fatal("self-extracting download differs from verified archive")
		}
		debW := request(s, "GET", "/api/linux-manual-setup?format=deb", s.admin, nil)
		mustCode(t, debW, http.StatusOK)
		rpmW := request(s, "GET", "/api/linux-manual-setup?format=rpm", s.admin, nil)
		mustCode(t, rpmW, http.StatusOK)
		injection := request(s, "GET", "/api/linux-manual-setup?format=injection&pkg=deb", s.admin, nil)
		mustCode(t, injection, http.StatusOK)
		want, err := manualPreloadInjection("deb", debW.Body.Bytes(), s.supportSettings())
		if err != nil || !bytes.Equal(want, injection.Body.Bytes()) {
			t.Fatal("DEB preload download differs from verified package", err)
		}
		injectionRpm := request(s, "GET", "/api/linux-manual-setup?format=injection&pkg=rpm", s.admin, nil)
		mustCode(t, injectionRpm, http.StatusOK)
		wantRpm, err := manualPreloadInjection("rpm", rpmW.Body.Bytes(), s.supportSettings())
		if err != nil || !bytes.Equal(wantRpm, injectionRpm.Body.Bytes()) {
			t.Fatal("RPM preload download differs from verified package", err)
		}
		if out := os.Getenv("VENTOY_MANUAL_OUTPUT"); out != "" {
			if err := os.WriteFile(strings.TrimSuffix(out, ".tar.gz")+"-injection.tar.gz", want, 0600); err != nil {
				t.Fatal(err)
			}
		}
		for _, pkg := range []struct {
			format, ext, contentType string
		}{
			{"deb", ".deb", "application/vnd.debian.binary-package"},
			{"rpm", ".rpm", "application/x-rpm"},
		} {
			pw := request(s, "GET", "/api/linux-manual-setup?format="+pkg.format, s.admin, nil)
			mustCode(t, pw, http.StatusOK)
			if pw.Header().Get("Content-Type") != pkg.contentType || !strings.Contains(pw.Header().Get("Content-Disposition"), pkg.ext) {
				t.Fatalf("%s download headers invalid: %v", pkg.format, pw.Header())
			}
			if pw.Header().Get("X-Content-SHA256") != fmt.Sprintf("%x", sha256.Sum256(pw.Body.Bytes())) {
				t.Fatalf("%s download checksum mismatch", pkg.format)
			}
			if bytes.Contains(pw.Body.Bytes(), []byte(s.admin)) {
				t.Fatalf("administrator token leaked in %s package", pkg.format)
			}
			if out := os.Getenv("VENTOY_MANUAL_OUTPUT"); out != "" {
				if err := os.WriteFile(strings.TrimSuffix(out, ".tar.gz")+pkg.ext, pw.Body.Bytes(), 0600); err != nil {
					t.Fatal(err)
				}
			}
		}
	}
}

func TestManualDriverArchiveBoundaries(t *testing.T) {
	for _, header := range []*tar.Header{
		{Name: e610ArchiveRoot + "/../../escape", Typeflag: tar.TypeReg},
		{Name: e610ArchiveRoot + "/link", Typeflag: tar.TypeSymlink, Linkname: "/etc/shadow"},
		{Name: "/etc/passwd", Typeflag: tar.TypeReg},
	} {
		var b bytes.Buffer
		z := gzip.NewWriter(&b)
		tw := tar.NewWriter(z)
		if err := tw.WriteHeader(header); err != nil {
			t.Fatal(err)
		}
		tw.Close()
		z.Close()
		if addManualDrivers(map[string][]byte{}, b.Bytes(), fmt.Sprintf("%x", sha256.Sum256(b.Bytes()))) == nil {
			t.Fatal("unsafe archive accepted", header.Name)
		}
	}
}
