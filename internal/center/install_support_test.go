package center

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"
)

type repositoryTransport func(*http.Request) (*http.Response, error)

func TestSetupIncludesBothConfiguredControllerFamilies(t *testing.T) {
	s := fixture(t)
	s.config.SoftwareDir, s.config.InstallerCacheDir = t.TempDir(), t.TempDir()
	s.config.PublicURL, s.config.InstallerCacheURL = "https://192.0.2.2:26080", "http://192.0.2.2:26081"
	for _, alternate := range []string{"", "https://[2001:db8::2]:26080"} {
		s.config.PXEIPv6URL = alternate
		files := s.supportSettings()
		if string(files["support-cache-url"]) != "http://192.0.2.2:26081/installer-cache\n" ||
			(alternate == "" && len(files["support-cache-url6"]) != 0) ||
			(alternate != "" && string(files["support-cache-url6"]) != "http://[2001:db8::2]:26081/installer-cache\n") {
			t.Fatal("wrong setup cache endpoints for", alternate)
		}
		s.addSoftwareClient(files)
		var client struct{ URL, URL6 string }
		if err := json.Unmarshal(files["software-client.json"], &client); err != nil {
			t.Fatal(err)
		}
		if client.URL != s.config.PublicURL || client.URL6 != alternate {
			t.Fatal("setup software endpoints differ from the configured controller", client)
		}
	}
}

func TestInstallerCacheConfigAndInstallerRouting(t *testing.T) {
	s := fixture(t)
	valid := s.config
	valid.InstallerCacheDir = t.TempDir()
	valid.InstallerCacheListen = "127.0.0.1:26081"
	valid.InstallerCacheURL = "http://127.0.0.1:26081"
	path := filepath.Join(t.TempDir(), "config.json")
	for _, raw := range []string{valid.InstallerCacheURL, "https://127.0.0.1:26081", "http://127.0.0.2:26081", "http://127.0.0.1:26082", "http://127.0.0.1:26081/path", "http://user@127.0.0.1:26081", "%"} {
		c := valid
		c.InstallerCacheURL = raw
		b, _ := json.Marshal(c)
		if err := os.WriteFile(path, b, 0600); err != nil {
			t.Fatal(err)
		}
		_, err := loadConfig(path)
		if (err == nil) != (raw == valid.InstallerCacheURL) {
			t.Fatalf("cache origin %q: %v", raw, err)
		}
	}
	s.config = valid
	s.config.PXEIPv6URL = "https://[240e:1:2::2]:26080"
	s.ca, _ = syntheticServicePEM(t)
	j := createFixtureJob(t, s, "ubuntu", false)
	restoreRE := regexp.MustCompile(`printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d > /target/usr/local/sbin/ventoy-restore-apt`)
	for _, tc := range []struct{ profile, os, file, want, mode string }{
		{"ubuntu-22.04", "ubuntu", "user-data", "/installer-cache/ubuntu", "active"},
		{"ubuntu-24.10", "ubuntu", "user-data", "/installer-cache/ubuntu-archive", "archived"},
		{"debian-12", "debian", "preseed.cfg", "/installer-cache/debian", ""},
		{"debian-10", "debian", "preseed.cfg", "/installer-cache/debian-archive", ""},
	} {
		j.Profile, j.OS = tc.profile, tc.os
		files, err := s.renderFiles(j)
		if err != nil {
			t.Fatal(tc.profile, err)
		}
		if !strings.Contains(files[tc.file], tc.want) || !strings.Contains(files[tc.file], "127.0.0.1:26081") {
			t.Fatal("missing installer cache route", tc.profile)
		}
		if strings.Contains(files[tc.file], "trusted=yes") || strings.Contains(files[tc.file], "AllowInsecureRepositories \"true\"") {
			t.Fatal("signature validation bypassed", tc.profile)
		}
		if tc.os == "ubuntu" {
			m := restoreRE.FindStringSubmatch(files[tc.file])
			if m == nil {
				t.Fatal("missing ventoy-restore-apt in", tc.profile)
			}
			raw, err := base64.StdEncoding.DecodeString(m[1])
			if err != nil {
				t.Fatal(err)
			}
			script := string(raw)
			if !strings.Contains(script, "python3 - '"+tc.mode+"' 'http://127.0.0.1:26081/installer-cache' 'http://[240e:1:2::2]:26081/installer-cache'") {
				t.Fatalf("unexpected restore-apt args for %s: %s", tc.profile, strings.SplitN(script, "\n", 4)[2])
			}
		}
	}
}

func TestRevalidateManagedPreloadLargerThanTextLimit(t *testing.T) {
	dir := t.TempDir()
	data := strings.Repeat("x", 3<<20)
	for _, name := range []string{"setup.tar.gz", "answer.cfg"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
	}
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	b, err := readManagedFile(root, "setup.tar.gz")
	if err != nil || string(b) != data {
		t.Fatal("real preload could not be verified", err)
	}
	if _, err := readManagedFile(root, "answer.cfg"); err == nil {
		t.Fatal("text size limit removed")
	}
}

func (f repositoryTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestInstallerCacheConcurrentMissesWaitAndCoalesce(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	var mu sync.Mutex
	counts := map[string]int{}
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(r *http.Request) (*http.Response, error) {
		mu.Lock()
		counts[r.URL.Path]++
		mu.Unlock()
		time.Sleep(50 * time.Millisecond)
		return &http.Response{StatusCode: 200, Header: make(http.Header), ContentLength: 3, Body: io.NopCloser(strings.NewReader("abc"))}, nil
	})}
	var group sync.WaitGroup
	for _, name := range []string{"a", "a", "b", "c", "b", "c"} {
		group.Add(1)
		go func(name string) {
			defer group.Done()
			w := request(s, "GET", "/installer-cache/ubuntu/pool/"+name+".deb", "", nil)
			if w.Code != 200 || w.Body.String() != "abc" {
				t.Errorf("concurrent request failed: %d %s", w.Code, w.Body.String())
			}
		}(name)
	}
	group.Wait()
	if len(counts) != 3 {
		t.Fatal(counts)
	}
	for _, count := range counts {
		if count != 1 {
			t.Fatal("duplicate cache download", counts)
		}
	}
}

func TestInstallerCacheAuthenticBytesOfflineHitsAndBoundaries(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	s.config.InstallerCacheMaxBytes = 4096
	count := 0
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(r *http.Request) (*http.Response, error) {
		count++
		if r.URL.Scheme != "https" || r.URL.Host != "archive.ubuntu.com" {
			t.Fatalf("unexpected upstream %s", r.URL)
		}
		return &http.Response{StatusCode: 200, Header: make(http.Header), ContentLength: 13, Body: io.NopCloser(strings.NewReader("signed-object"))}, nil
	})}
	path := "/installer-cache/ubuntu/pool/main/g/grub/grub-test.deb"
	mustCode(t, request(s, "GET", path, "", nil), 200)
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(r *http.Request) (*http.Response, error) { return nil, errors.New("offline") })}
	hit := request(s, "GET", path, "", nil)
	mustCode(t, hit, 200)
	if hit.Body.String() != "signed-object" || count != 1 || hit.Header().Get("X-Ventoy-Cache") != "HIT" {
		t.Fatal("cache changed bytes or fetched a cached package")
	}
	for _, p := range []string{"/installer-cache/ubuntu/pool/another.deb", "/installer-cache/ubuntu/dists/jammy/InRelease"} {
		mustCode(t, request(s, "GET", p, "", nil), 502)
	}
	for _, p := range []string{"/installer-cache/arbitrary/pool/a.deb", "/installer-cache/ubuntu/etc/passwd", "/installer-cache/ubuntu/pool/a.deb?url=http://127.0.0.1"} {
		mustCode(t, request(s, "GET", p, "", nil), 400)
	}
	for _, p := range []string{"pool/../secret", "../pool/a", "pool/a%2f..", "pool/a\\b", "pool/a?x"} {
		if _, err := installerUpstream("ubuntu", p); err == nil {
			t.Fatalf("allowed %s", p)
		}
	}
	req := httptest.NewRequest("GET", path, nil)
	req.Header.Set("Range", "bytes=0-5")
	w := httptest.NewRecorder()
	s.Handler().ServeHTTP(w, req)
	mustCode(t, w, 206)
	if w.Body.String() != "signed" {
		t.Fatal("range response corrupted")
	}
	mustCode(t, request(s, "GET", "/api/installer-cache", "", nil), 401)
	mustCode(t, request(s, "GET", "/api/installer-cache", s.admin, nil), 200)
}

func TestInstallerCacheRejectsPartialDownloadsAndExternalRedirects(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	s.config.InstallerCacheMaxBytes = 100
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(r *http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 200, Header: make(http.Header), ContentLength: 80, Body: io.NopCloser(strings.NewReader("partial"))}, nil
	})}
	mustCode(t, request(s, "GET", "/installer-cache/debian/pool/main/test.deb", "", nil), 502)
	files, _ := os.ReadDir(s.config.InstallerCacheDir)
	if len(files) != 0 {
		t.Fatal("partial download became a cache object")
	}
	for _, raw := range []string{"http://archive.ubuntu.com/ubuntu/a", "https://localhost/a", "https://192.168.1.2/a", "https://archive.ubuntu.com:444/a", "https://user@archive.ubuntu.com/a"} {
		req, _ := http.NewRequest("GET", raw, nil)
		if installerHTTPClient().CheckRedirect(req, nil) == nil {
			t.Fatalf("unsafe redirect allowed %s", raw)
		}
	}
	// Only owned hash-named regular files count toward eviction; never foreign files.
	os.WriteFile(filepath.Join(s.config.InstallerCacheDir, strings.Repeat("z", 64)+".data"), []byte("keep"), 0600)
	items, total, scanErr := cacheInventory(s.config.InstallerCacheDir, nil, false)
	if scanErr != nil {
		t.Fatal(scanErr)
	}
	if len(items) != 0 || total != 0 {
		t.Fatal("foreign file included in eviction")
	}
}

func TestInstallerCacheMetadataFallsBackOnlyOnTemporaryFailure(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	const index = "/installer-cache/ubuntu/dists/noble/InRelease"
	const pkg = "/installer-cache/ubuntu/pool/a.deb"
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(r *http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 200, Header: make(http.Header), ContentLength: 3, Body: io.NopCloser(strings.NewReader("abc"))}, nil
	})}
	for _, p := range []string{index, pkg} {
		mustCode(t, request(s, "GET", p, "", nil), 200)
	}
	ageEntries := func(age time.Duration) {
		t.Helper()
		entries, err := os.ReadDir(s.config.InstallerCacheDir)
		if err != nil {
			t.Fatal(err)
		}
		when := time.Now().Add(-age)
		for _, e := range entries {
			if err = os.Chtimes(filepath.Join(s.config.InstallerCacheDir, e.Name()), when, when); err != nil {
				t.Fatal(err)
			}
		}
	}
	ageEntries(time.Hour)
	for _, code := range []int{0, 429, 503, 200, 404} {
		s.cacheClient = &http.Client{Transport: repositoryTransport(func(r *http.Request) (*http.Response, error) {
			deadline, ok := r.Context().Deadline()
			if !ok || time.Until(deadline) > installerMetadataRefreshTimeout {
				t.Error("refresh is missing its short deadline")
			}
			if code == 0 {
				return nil, errors.New("offline")
			}
			// A 200 with a truncated body also keeps the last complete index.
			return &http.Response{StatusCode: code, Header: make(http.Header), ContentLength: 99, Body: io.NopCloser(strings.NewReader("partial"))}, nil
		})}
		w := request(s, "GET", index, "", nil)
		if code == 404 {
			mustCode(t, w, 404)
			continue
		}
		mustCode(t, w, 200)
		if w.Header().Get("X-Ventoy-Cache") != "STALE" || w.Body.String() != "abc" {
			t.Fatal("previous index was modified or fallback was not identified")
		}
	}
	ageEntries(installerMetadataFallbackAge + time.Hour)
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(r *http.Request) (*http.Response, error) {
		return nil, errors.New("offline")
	})}
	mustCode(t, request(s, "GET", index, "", nil), 502)
	mustCode(t, request(s, "GET", pkg, "", nil), 200)
}

func TestBootReportIDPreservesStateChanges(t *testing.T) {
	meta := map[string]string{"node_id": "qa-node", "boot_id": "qa-boot", "setup_status": "PRELOADED_ONLY"}
	first := resultReportID("Booted installed system: host\nCenter completion: PENDING\nresync=3%\n", meta)
	if first == "" || first != resultReportID("Booted installed system: host\nCenter completion: PENDING\nresync=4%\n", meta) {
		t.Fatal("routine changes created a new report")
	}
	if first == resultReportID("Booted installed system: host\nCenter completion: CONFIRMED\n", meta) {
		t.Fatal("completion confirmation was deduplicated")
	}
	if resultReportID("Expected setup SHA-256: old", meta) == resultReportID("Expected setup SHA-256: changed", meta) {
		t.Fatal("a change to the expected setup checksum was deduplicated")
	}
	meta["setup_status"] = "VERIFIED"
	if first == resultReportID("Booted installed system: host\nCenter completion: PENDING\n", meta) {
		t.Fatal("setup state change was deduplicated")
	}
}

func TestReportRetentionPrefersFailuresAndDeduplicatesResults(t *testing.T) {
	s, entry := pxeFixture(t, "rocky-9")
	dir := filepath.Join(s.config.DataDir, "installation-reports")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	// A valid report can exceed 256 KiB on disk due to JSON escaping.
	large, err := json.Marshal(InstallationReport{Kind: "result", Text: strings.Repeat(">", 50<<10)})
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 500; i++ {
		kind := "result"
		if i == 0 {
			kind = "failure"
		}
		file := filepath.Join(dir, fmt.Sprintf("%032x.json", i))
		body := []byte(fmt.Sprintf(`{"kind":"%s"}`, kind))
		if i == 2 {
			body = large
		}
		if err := os.WriteFile(file, body, 0600); err != nil {
			t.Fatal(err)
		}
		old := time.Now().Add(time.Duration(i-500) * time.Hour)
		if err := os.Chtimes(file, old, old); err != nil {
			t.Fatal(err)
		}
	}
	// Acceptance records predate the evidence archive. Their reports remain
	// downloadable even after rotation removes them from the recent list.
	referenced := fmt.Sprintf("%032x", 1)
	acceptanceDir := filepath.Join(s.config.DataDir, "acceptance")
	if err := os.MkdirAll(acceptanceDir, 0700); err != nil {
		t.Fatal(err)
	}
	record, err := json.Marshal(AcceptanceRecord{Reports: []string{referenced}})
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(acceptanceDir, randomID(16)+".json"), record, 0600); err != nil {
		t.Fatal(err)
	}
	submit := func(boot string) *httptest.ResponseRecorder {
		r := httptest.NewRequest("POST", "/diagnostics/v1/report", strings.NewReader("VC_META node_id=qa-node\nVC_META boot_id="+boot+"\nBooted installed system: host\n"))
		r.Header.Set("Authorization", "Bearer "+s.diagnosticToken())
		r.Header.Set("X-Ventoy-Report-Kind", "result")
		w := httptest.NewRecorder()
		s.Handler().ServeHTTP(w, r)
		return w
	}
	mustCode(t, submit("qa-boot"), 201)
	mustCode(t, submit("qa-boot"), 200)
	if _, err := os.Stat(filepath.Join(dir, fmt.Sprintf("%032x.json", 0))); err != nil {
		t.Fatal("oldest failure was evicted", err)
	}
	if _, err := os.Stat(filepath.Join(dir, fmt.Sprintf("%032x.json", 1))); !os.IsNotExist(err) {
		t.Fatal("oldest routine report was not evicted", err)
	}
	w := request(s, "GET", "/api/installation-reports/"+referenced, s.admin, nil)
	mustCode(t, w, 200)
	if w.Body.String() != `{"kind":"result"}` {
		t.Fatalf("archived evidence changed: %s", w.Body.String())
	}
	// Register the next oldest report after the historical index is loaded.
	id := fmt.Sprintf("%032x", 2)
	a := AcceptanceRecord{EntryID: entry.ID, Release: Version, Mode: "automatic", Platform: "VM", Storage: "single", Node: "qa-node", Result: "failed", Reports: []string{id}}
	mustCode(t, request(s, "POST", "/api/acceptance", s.admin, a), 201)
	s.lastReport = time.Time{}
	mustCode(t, submit("qa-second-boot"), 201)
	w = request(s, "GET", "/api/installation-reports/"+id, s.admin, nil)
	mustCode(t, w, 200)
	if w.Body.String() != string(large) {
		t.Fatal("large referenced evidence was changed or truncated")
	}
}

func TestDiagnosticCapabilityRedactionAndObservationDoesNotChangeJob(t *testing.T) {
	s := fixture(t)
	j := createFixtureJob(t, s, "ubuntu", false)
	before, _ := json.Marshal(s.store.snapshot())
	submit := func(token, kind, body string) *httptest.ResponseRecorder {
		r := httptest.NewRequest("POST", "/diagnostics/v1/report", strings.NewReader(body))
		r.Header.Set("Authorization", "Bearer "+token)
		r.Header.Set("X-Ventoy-Report-Kind", kind)
		w := httptest.NewRecorder()
		s.Handler().ServeHTTP(w, r)
		return w
	}
	mustCode(t, submit(s.admin, "failure", "error"), 401)
	cap := s.diagnosticToken()
	mustCode(t, request(s, "GET", "/api/overview", cap, nil), 401)
	mustCode(t, submit(cap, "unknown", "error"), 400)
	mustCode(t, submit(cap, "failure", strings.Repeat("x", 65537)), 400)
	body := "Existing LVM members require manual storage preparation\nVC_META failure_stage=storage-guard\nVC_META exit_status=7\nAuthorization: Bearer SECRET\n" + s.admin + "\n" + cap + "\n" + j.Request.Password + "\nPane is dead\n"
	w := submit(cap, "observed", body)
	mustCode(t, w, 201)
	var receipt map[string]string
	json.Unmarshal(w.Body.Bytes(), &receipt)
	path := "/api/installation-reports/" + receipt["id"]
	mustCode(t, request(s, "GET", path, cap, nil), 401)
	report := request(s, "GET", path, s.admin, nil)
	mustCode(t, report, 200)
	for _, secret := range []string{"SECRET", s.admin, cap, j.Request.Password} {
		if strings.Contains(report.Body.String(), secret) {
			t.Fatal("secret leaked")
		}
	}
	if !strings.Contains(report.Body.String(), "Existing LVM") || receipt["category"] != "storage" {
		t.Fatal("original reason lost")
	}
	var stored InstallationReport
	if err := json.Unmarshal(report.Body.Bytes(), &stored); err != nil {
		t.Fatal(err)
	}
	if stored.Metadata["failure_stage"] != "storage-guard" || stored.Metadata["exit_status"] != "7" {
		t.Fatal("failure stage or exit status missing from the report")
	}
	after, _ := json.Marshal(s.store.snapshot())
	if string(before) != string(after) {
		t.Fatal("observation changed installation authority or state")
	}
	mustCode(t, request(s, "GET", "/api/installation-reports", s.admin, nil), 200)
	mustCode(t, submit(cap, "result", "result"), 429)
	category, _ := classifyReport("Could not resolve archive.ubuntu.com\nlsblk sda2 LVM2_member")
	if category != "network" {
		t.Fatal("ordinary storage inventory masked real failure")
	}
}

func TestDiskDetectionReportsUseStorageGuidance(t *testing.T) {
	for _, reason := range []string{
		"No internal disk detected. Check firmware storage settings",
		"No verified internal disk detected",
		"Missing or unsupported disk_serial",
		"Unsupported storage metadata: isw_raid_member",
		"Target disk not uniquely identified",
		"Hardware or mount state changed before authorization",
		"Read-only or removable target rejected",
	} {
		category, advice := classifyReport(reason)
		if category != "storage" || advice == "" {
			t.Errorf("%q: expected storage guidance, got %q, %q", reason, category, advice)
		}
	}
}
