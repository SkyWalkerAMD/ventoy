package center

import (
	"context"
	"crypto/md5"
	"crypto/sha1"
	"crypto/sha256"
	"crypto/sha512"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func cacheResponse(body string) *http.Response {
	return &http.Response{
		StatusCode: http.StatusOK, Header: make(http.Header),
		ContentLength: int64(len(body)), Body: io.NopCloser(strings.NewReader(body)),
	}
}

func fixtureCachePath(t *testing.T, dir, name string) string {
	t.Helper()
	upstream, err := installerUpstream("ubuntu", name)
	if err != nil {
		t.Fatal(err)
	}
	return filepath.Join(dir, fmt.Sprintf("%x.data", sha256.Sum256([]byte(upstream))))
}

type blockedCacheWriter struct {
	*httptest.ResponseRecorder
	started chan struct{}
	gate    <-chan struct{}
	once    sync.Once
}

func (w *blockedCacheWriter) Write(p []byte) (int, error) {
	w.once.Do(func() { close(w.started) })
	<-w.gate
	return w.ResponseRecorder.Write(p)
}

func TestInstallerCacheReleasesSlotBeforeServingDownstream(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	s.config.InstallerCacheConcurrency = 1
	s.config.InstallerCacheMaxBytes = 32
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
		return cacheResponse(strings.Repeat("x", 16)), nil
	})}
	gate := make(chan struct{})
	done := make(chan struct{})
	slow := &blockedCacheWriter{ResponseRecorder: httptest.NewRecorder(), started: make(chan struct{}), gate: gate}
	go func() {
		defer close(done)
		s.Handler().ServeHTTP(slow, httptest.NewRequest("GET", "/installer-cache/ubuntu/pool/first.deb", nil))
	}()
	defer func() { close(gate); <-done }()
	select {
	case <-slow.started:
	case <-time.After(5 * time.Second):
		t.Fatal("first downstream did not receive the published file")
	}
	s.cacheMu.Lock()
	active, reserved := len(s.cacheFlights), s.cacheReserved
	s.cacheMu.Unlock()
	if active != 0 || reserved != 0 {
		t.Fatalf("slow downstream still holds %d upstream slots and %d bytes", active, reserved)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	next := httptest.NewRecorder()
	s.Handler().ServeHTTP(next, httptest.NewRequest("GET", "/installer-cache/ubuntu/pool/second.deb", nil).WithContext(ctx))
	mustCode(t, next, 200)
	if next.Body.Len() != 16 {
		t.Fatal("second cold request did not finish while the first downstream was blocked")
	}
}

func TestInstallerCacheRefreshAccountsForBothCompleteVersions(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	s.config.InstallerCacheMaxBytes = 100
	content := strings.Repeat("a", 60)
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
		return cacheResponse(content), nil
	})}
	const name = "dists/noble/InRelease"
	const endpoint = "/installer-cache/ubuntu/" + name
	mustCode(t, request(s, "GET", endpoint, "", nil), 200)
	old := content
	content = "other"
	mustCode(t, request(s, "GET", "/installer-cache/ubuntu/pool/keep.deb", "", nil), 200)
	content = strings.Repeat("b", 60)
	file := fixtureCachePath(t, s.config.InstallerCacheDir, name)
	when := time.Now().Add(-time.Hour)
	if err := os.Chtimes(file, when, when); err != nil {
		t.Fatal(err)
	}
	w := request(s, "GET", endpoint, "", nil)
	mustCode(t, w, 200)
	if w.Body.String() != old || w.Header().Get("X-Ventoy-Cache") != "STALE" {
		t.Fatal("refresh ignored the old file during admission or discarded its fallback")
	}
	if _, err := os.Stat(fixtureCachePath(t, s.config.InstallerCacheDir, "pool/keep.deb")); err != nil {
		t.Fatal("impossible refresh evicted an offline package", err)
	}
	s.config.InstallerCacheMaxBytes = 120
	w = request(s, "GET", endpoint, "", nil)
	mustCode(t, w, 200)
	if w.Body.String() != content || w.Header().Get("X-Ventoy-Cache") == "STALE" {
		t.Fatal("exactly enough peak space did not permit a refresh")
	}
}

func TestInstallerCacheAccountsForReadersAcrossRefresh(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	s.config.InstallerCacheMaxBytes = 20
	const name = "dists/noble/InRelease"
	const endpoint = "/installer-cache/ubuntu/" + name
	old := strings.Repeat("o", 8)
	next := old
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
		return cacheResponse(next), nil
	})}
	mustCode(t, request(s, "GET", endpoint, "", nil), 200)
	path := fixtureCachePath(t, s.config.InstallerCacheDir, name)
	when := time.Now().Add(-time.Hour)
	if err := os.Chtimes(path, when, when); err != nil {
		t.Fatal(err)
	}
	reader := s.openCache(filepath.Base(path), false, true)
	if reader == nil {
		t.Fatal("could not open the previous metadata")
	}
	var closeReader sync.Once
	closeFile := func() { s.closeCache(reader) }
	defer closeReader.Do(closeFile)
	next = strings.Repeat("n", 8)
	w := request(s, "GET", endpoint, "", nil)
	mustCode(t, w, 200)
	// Windows may keep the old file under its name until the reader closes.
	// Unix can replace it immediately but must count both versions on disk.
	if w.Header().Get("X-Ventoy-Cache") == "STALE" {
		if w.Body.String() != old || s.cacheHeld != 0 {
			t.Fatalf("unexpected retained file: %q, held %d", w.Body, s.cacheHeld)
		}
	} else if w.Body.String() != next || s.cacheHeld != int64(len(old)) {
		t.Fatalf("replaced file's bytes were lost: %q, held %d", w.Body, s.cacheHeld)
	}
	slowBody, err := io.ReadAll(reader.file)
	if err != nil || string(slowBody) != old {
		t.Fatalf("active reader lost its original bytes: %q, %v", slowBody, err)
	}
	next = strings.Repeat("p", 14)
	mustCode(t, request(s, "GET", "/installer-cache/ubuntu/pool/other.deb", "", nil), 507)
	closeReader.Do(closeFile)
	mustCode(t, request(s, "GET", "/installer-cache/ubuntu/pool/other.deb", "", nil), 200)
	if s.cacheHeld != 0 || len(s.cacheReaders) != 0 {
		t.Fatalf("readers leaked: %d held bytes, %d readers", s.cacheHeld, len(s.cacheReaders))
	}
}

// This listener runs the normal startup and cleanup path without a network socket.
type stoppedCacheListener struct{}

func (stoppedCacheListener) Accept() (net.Conn, error) { return nil, net.ErrClosed }
func (stoppedCacheListener) Close() error              { return nil }
func (stoppedCacheListener) Addr() net.Addr            { return &net.TCPAddr{} }

func TestInstallerCacheRecoversAbandonedTemporaryFiles(t *testing.T) {
	const interruptedDir = "VENTOY_TEST_INTERRUPTED_CACHE_DIR"
	if dir := os.Getenv(interruptedDir); dir != "" {
		// Exit while the download is open, as a killed controller would.
		f, err := os.CreateTemp(dir, fmt.Sprintf(".download-%d-", os.Getpid()))
		if err != nil {
			t.Fatal(err)
		}
		if _, err = f.WriteString("abc"); err != nil {
			t.Fatal(err)
		}
		os.Exit(23)
	}
	dir := t.TempDir()
	child := exec.Command(os.Args[0], "-test.run=^TestInstallerCacheRecoversAbandonedTemporaryFiles$")
	child.Env = append(os.Environ(), interruptedDir+"="+dir)
	var exit *exec.ExitError
	if out, err := child.CombinedOutput(); !errors.As(err, &exit) || exit.ExitCode() != 23 {
		t.Fatalf("interrupted writer: %v %s", err, out)
	}
	entries, err := os.ReadDir(dir)
	if err != nil || len(entries) != 1 {
		t.Fatalf("missing interrupted download: %v, %v", entries, err)
	}
	dead := entries[0].Name()
	live := fmt.Sprintf(".download-%d-111", os.Getpid())
	legacy, recent := ".download-333", ".download-444"
	foreign := ".download-owner-not-a-cache-file"
	object := strings.Repeat("f", 64) + ".data"
	for _, name := range []string{live, legacy, recent, foreign, object} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("abc"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	old := time.Now().Add(-time.Hour)
	for _, name := range []string{legacy, foreign} {
		if err := os.Chtimes(filepath.Join(dir, name), old, old); err != nil {
			t.Fatal(err)
		}
	}
	s := &Server{config: Config{InstallerCacheDir: dir, InstallerCacheMaxBytes: 7}}
	for _, staging := range []bool{true, false} {
		err := s.serveOn(context.Background(), &http.Server{}, stoppedCacheListener{}, staging)
		if !errors.Is(err, net.ErrClosed) {
			t.Fatal("unexpected test listener result", err)
		}
		if staging {
			if _, err := os.Stat(filepath.Join(dir, dead)); err != nil {
				t.Fatal("staging disturbed the production cache directory", err)
			}
		}
	}
	items, total, err := cacheInventory(dir, nil, false)
	if err != nil || len(items) != 1 || items[0].name != object || total != 9 {
		t.Fatalf("startup inventory: objects %v, bytes %d, error %v", items, total, err)
	}
	for _, name := range []string{dead, legacy} {
		if _, err := os.Stat(filepath.Join(dir, name)); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("abandoned %v not reclaimed: %v", name, err)
		}
	}
	for _, name := range []string{live, recent, foreign, object} {
		if _, err := os.Stat(filepath.Join(dir, name)); err != nil {
			t.Fatalf("live or unrelated file %v was removed: %v", name, err)
		}
	}
	flights := map[string]*cacheFlight{"current": {temp: live, reserved: 10}}
	if _, used, err := cacheInventory(dir, flights, false); err != nil || used != 6 {
		t.Fatalf("reserved temporary counted twice: %d, %v", used, err)
	}
	// Unowned temporary bytes still consume quota after a restart; recent
	// legacy writers and live PIDs cannot be evicted to make a new download fit.
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
		return cacheResponse("ab"), nil
	})}
	mustCode(t, request(s, "GET", "/installer-cache/ubuntu/pool/fixture.deb", "", nil), 507)
}

func TestInstallerCacheByHashRejectsCorruptionAndRecovers(t *testing.T) {
	const good, bad = "correct bytes", "damaged bytes"
	for algorithm, sum := range map[string]string{
		"MD5Sum": fmt.Sprintf("%x", md5.Sum([]byte(good))),
		"SHA1":   fmt.Sprintf("%x", sha1.Sum([]byte(good))),
		"SHA256": fmt.Sprintf("%x", sha256.Sum256([]byte(good))),
		"SHA512": fmt.Sprintf("%x", sha512.Sum512([]byte(good))),
	} {
		t.Run(algorithm, func(t *testing.T) {
			s := fixture(t)
			s.config.InstallerCacheDir = t.TempDir()
			name := "dists/noble/main/binary-amd64/by-hash/" + algorithm + "/" + sum
			url := "/installer-cache/ubuntu/" + name
			body, calls := bad, 0
			s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
				calls++
				return cacheResponse(body), nil
			})}
			mustCode(t, request(s, "GET", url, "", nil), 502)
			file := fixtureCachePath(t, s.config.InstallerCacheDir, name)
			if _, err := os.Stat(file); !errors.Is(err, os.ErrNotExist) {
				t.Fatal("published wrong by-hash content", err)
			}
			body = good
			mustCode(t, request(s, "GET", url, "", nil), 200)
			if err := os.WriteFile(file, []byte(bad), 0600); err != nil {
				t.Fatal(err)
			}
			r := httptest.NewRequest("GET", url, nil)
			r.Header.Set("Range", "bytes=0-6")
			w := httptest.NewRecorder()
			s.Handler().ServeHTTP(w, r)
			mustCode(t, w, 206)
			if w.Body.String() != "correct" || calls != 3 {
				t.Fatalf("partial request reused corruption: %q, upstream calls %d", w.Body.String(), calls)
			}
			// Fully offline hits still verify the bytes read from disk.
			s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
				return nil, errors.New("offline")
			})}
			w = request(s, "GET", url, "", nil)
			mustCode(t, w, 200)
			if w.Body.String() != good {
				t.Fatal("cached by-hash bytes changed")
			}
			mustCode(t, request(s, "GET", url+"f", "", nil), 400)
		})
	}
	t.Run("other repository hash family", func(t *testing.T) {
		s := fixture(t)
		s.config.InstallerCacheDir = t.TempDir()
		const name = "dists/noble/main/by-hash/OtherHash/object"
		const url = "/installer-cache/ubuntu/" + name
		s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
			return cacheResponse(good), nil
		})}
		mustCode(t, request(s, "GET", url, "", nil), 200)
		when := time.Now().Add(-2 * installerMetadataFallbackAge)
		if err := os.Chtimes(fixtureCachePath(t, s.config.InstallerCacheDir, name), when, when); err != nil {
			t.Fatal(err)
		}
		s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
			return nil, errors.New("offline")
		})}
		w := request(s, "GET", url, "", nil)
		mustCode(t, w, 200)
		if w.Body.String() != good {
			t.Fatal("changed the object served for the package manager's hash check")
		}
	})
}

func TestInstallerCacheAdminVerifiesAndEvictsOnlyCorruptPackage(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	body := "bad!"
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
		return cacheResponse(body), nil
	})}
	const pkg = "pool/main/f/fixture/fixture.deb"
	const pkgURL = "/installer-cache/ubuntu/" + pkg
	const adminURL = "/api/installer-cache/verify"
	good := map[string]string{"origin": "ubuntu", "path": pkg, "sha256": fmt.Sprintf("%x", sha256.Sum256([]byte("good")))}
	mustCode(t, request(s, "GET", pkgURL, "", nil), 200)
	mustCode(t, request(s, "GET", "/installer-cache/ubuntu/pool/keep.deb", "", nil), 200)
	mustCode(t, request(s, "POST", adminURL, "", good), 401)
	mustCode(t, request(s, "POST", adminURL, s.admin, map[string]string{"origin": "ubuntu", "path": pkg, "sha256": "x"}), 400)
	verify := func(wantMatch bool) {
		t.Helper()
		w := request(s, "POST", adminURL, s.admin, good)
		mustCode(t, w, 200)
		var result struct{ Verified, Evicted bool }
		if err := json.Unmarshal(w.Body.Bytes(), &result); err != nil || result.Verified != wantMatch || result.Evicted == wantMatch {
			t.Fatalf("unexpected verify response: %s", w.Body)
		}
	}
	verify(false)
	mustCode(t, request(s, "POST", adminURL, s.admin, good), 404)
	keep := fixtureCachePath(t, s.config.InstallerCacheDir, "pool/keep.deb")
	if _, err := os.Stat(keep); err != nil {
		t.Fatal("another object was evicted", err)
	}
	body = "good"
	w := request(s, "GET", pkgURL, "", nil)
	mustCode(t, w, 200)
	if w.Body.String() != body {
		t.Fatal("APT did not receive the refetched package")
	}
	verify(true)
}

type joinedCacheContext struct {
	context.Context
	waiting chan struct{}
	once    sync.Once
}

func (c *joinedCacheContext) Done() <-chan struct{} {
	c.once.Do(func() { close(c.waiting) })
	return c.Context.Done()
}

func TestInstallerCacheCoalescedNotFoundKeepsUpstreamStatus(t *testing.T) {
	s := fixture(t)
	s.config.InstallerCacheDir = t.TempDir()
	gate, started := make(chan struct{}), make(chan struct{})
	var first, release sync.Once
	var calls atomic.Int32
	s.cacheClient = &http.Client{Transport: repositoryTransport(func(*http.Request) (*http.Response, error) {
		calls.Add(1)
		first.Do(func() { close(started) })
		<-gate
		res := cacheResponse("")
		res.StatusCode = 404
		return res, nil
	})}
	const url = "/installer-cache/ubuntu/dists/noble/Translation-fixture"
	results := make(chan *httptest.ResponseRecorder, 2)
	var senders sync.WaitGroup
	defer func() { release.Do(func() { close(gate) }); senders.Wait() }()
	senders.Go(func() { results <- request(s, "GET", url, "", nil) })
	select {
	case <-started:
	case <-time.After(5 * time.Second):
		t.Fatal("leader did not contact fixture repository")
	}
	ctx := &joinedCacheContext{Context: context.Background(), waiting: make(chan struct{})}
	senders.Go(func() {
		w := httptest.NewRecorder()
		s.Handler().ServeHTTP(w, httptest.NewRequest("GET", url, nil).WithContext(ctx))
		results <- w
	})
	select {
	case <-ctx.waiting:
	case <-time.After(5 * time.Second):
		t.Fatal("second request did not join the same download")
	}
	release.Do(func() { close(gate) })
	a, b := <-results, <-results
	mustCode(t, a, 404)
	mustCode(t, b, 404)
	if calls.Load() != 1 || a.Body.String() != b.Body.String() {
		t.Fatalf("404 not shared: calls %d, messages %q %q", calls.Load(), a.Body.String(), b.Body.String())
	}
}
