package center

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// Only the generated first-boot script and the loopback fixture run. Every
// writable target path and every systemd command is redirected to the fixture.
func TestGeneratedBootstrapRecovery(t *testing.T) {
	for _, scenario := range []string{"version-mismatch", "network-recovery", "lost-reply", "invalid-reply", "permanent-refusal", "offline-deadline"} {
		t.Run(scenario, func(t *testing.T) {
			s := fixture(t)
			job := arm(t, s, createFixtureJob(t, s, "rocky", false))
			path := "/bootstrap/" + job.ID
			mustCode(t, request(s, "POST", path+"/event", job.Token, map[string]string{"state": "installing"}), 200)
			var reply, calls atomic.Int32
			var truncate atomic.Bool
			handler := s.Handler()
			center := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if truncate.Swap(false) {
					recorded := httptest.NewRecorder()
					handler.ServeHTTP(recorded, r)
					w.Header().Set("Content-Length", "128")
					w.WriteHeader(recorded.Code)
					w.Write([]byte("{"))
					return
				}
				if code := reply.Load(); code != 0 {
					w.WriteHeader(int(code))
					return
				}
				handler.ServeHTTP(w, r)
			}))
			defer center.Close()
			profile, err := pxeProfile(job.Profile)
			if err != nil {
				t.Fatal(err)
			}
			d := renderData{PrivateJob: job, Target: profile, Base: center.URL + path}
			d.VersionCheck, err = render("version-check.sh", d)
			if err != nil {
				t.Fatal(err)
			}
			bootstrap, err := render("bootstrap.sh", d)
			if err != nil {
				t.Fatal(err)
			}
			dir := t.TempDir()
			bootstrap = strings.NewReplacer(
				"/var/lib/ventoy-center", `"$VC_TEST_DIR"/state`,
				"/usr/local/lib/ventoy-install-support", `"$VC_TEST_DIR"/support`,
				"/usr/local/sbin/ventoy-center-bootstrap", `"$VC_TEST_DIR"/bootstrap`,
				"/etc/os-release", `"$VC_TEST_DIR"/os-release`,
			).Replace(bootstrap)
			t.Setenv("VC_TEST_DIR", dir)
			t.Setenv("PATH", filepath.Join(dir, "bin")+":"+os.Getenv("PATH"))
			t.Setenv("no_proxy", "127.0.0.1,localhost")
			t.Setenv("NO_PROXY", "127.0.0.1,localhost")
			for _, name := range []string{"bin", "state", "support"} {
				if err := os.Mkdir(filepath.Join(dir, name), 0700); err != nil {
					t.Fatal(err)
				}
			}
			files := map[string]string{
				"bin/hostname":                  "#!/bin/sh\necho LAB-001\n",
				"bin/sleep":                     "#!/bin/sh\nexit 0\n",
				"bin/systemctl":                 "#!/bin/sh\nexit 0\n",
				"os-release":                    "ID=rocky\nVERSION_ID=8\n",
				"support/support-diagnostic.sh": "printf '%s\\n' \"$@\" > \"$VC_TEST_DIR/diagnostic\"\n",
			}
			if scenario != "version-mismatch" {
				files["state/automatic-checks"] = "completion=installed\n"
			}
			for name, contents := range files {
				if err := os.WriteFile(filepath.Join(dir, name), []byte(contents), 0700); err != nil {
					t.Fatal(err)
				}
			}
			run := func(want int) {
				t.Helper()
				cmd := exec.Command("bash")
				cmd.Stdin = strings.NewReader(bootstrap)
				output, err := cmd.CombinedOutput()
				got := 0
				if err != nil {
					var exit *exec.ExitError
					if !errors.As(err, &exit) {
						t.Fatal(err)
					}
					got = exit.ExitCode()
				}
				if got != want {
					t.Fatalf("bootstrap exit %d, want %d: %s", got, want, output)
				}
			}
			assertFile := func(name, contains string) {
				t.Helper()
				out, err := os.ReadFile(filepath.Join(dir, name))
				if err != nil || !strings.Contains(string(out), contains) {
					t.Fatalf("%s missing %q: %v", name, contains, err)
				}
			}
			switch scenario {
			case "version-mismatch":
				run(1)
				assertFile("diagnostic", "first-boot-os-version")
				if savedJob(s, job.ID).State != "failed" || calls.Load() != 1 {
					t.Fatal("version mismatch did not report a single failed transition")
				}
			case "network-recovery":
				reply.Store(503)
				run(75)
				if savedJob(s, job.ID).State != "installing" || calls.Load() != 3 {
					t.Fatal("transient failure did not schedule a bounded retry")
				}
				reply.Store(0)
				run(0)
				assertFile("state/completion-confirmed", "installed")
				if savedJob(s, job.ID).State != "installed" || calls.Load() != 4 {
					t.Fatal("saved completion did not recover")
				}
			case "lost-reply":
				truncate.Store(true)
				run(0)
				assertFile("state/completion-confirmed", "installed")
				completed := savedJob(s, job.ID)
				if calls.Load() != 2 || completed.State != "installed" || completed.Events[len(completed.Events)-2].State == "installed" {
					t.Fatal("a truncated reply did not recover through an idempotent completion")
				}
			case "invalid-reply":
				reply.Store(200)
				run(1)
				assertFile("state/completion-rejected", "Invalid completion receipt")
				if calls.Load() != 1 || savedJob(s, job.ID).State != "installing" {
					t.Fatal("empty HTTP success was accepted as a completion receipt")
				}
			case "permanent-refusal":
				reply.Store(410)
				run(1)
				assertFile("state/completion-rejected", "HTTP 410")
				run(1)
				if calls.Load() != 1 {
					t.Fatal("permanently rejected completion was retried")
				}
			case "offline-deadline":
				expired := time.Now().Add(-completionRetryWindow - time.Hour)
				if err := os.Chtimes(filepath.Join(dir, "state", "automatic-checks"), expired, expired); err != nil {
					t.Fatal(err)
				}
				run(1)
				assertFile("state/completion-rejected", "window elapsed")
				if calls.Load() != 0 {
					t.Fatal("expired local completion was sent")
				}
			}
		})
	}
}
