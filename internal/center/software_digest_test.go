package center

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestSoftwareDigestWaitsForTimestampResolution(t *testing.T) {
	path := filepath.Join(t.TempDir(), "fixture")
	if err := os.WriteFile(path, []byte("one"), 0600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	rev, err := softwareFileRevision(f)
	if err != nil {
		t.Fatal(err)
	}
	stamp := time.Unix(0, rev.change)
	var cache softwareDigestCache
	for _, elapsed := range []time.Duration{0, time.Second, 2 * time.Second, time.Minute} {
		previous := cache.entries[path]
		digest, err := cache.sumAt(context.Background(), path, f, 3, stamp.Add(elapsed))
		if err != nil || digest.sum != fmt.Sprintf("%x", sha256.Sum256([]byte("one"))) {
			t.Fatalf("hash at %s: %s, %v", elapsed, digest.sum, err)
		}
		if (cache.entries[path] != nil) != (rev.cacheOK && elapsed >= 2*time.Second) {
			t.Fatalf("wrong cache admission at %s", elapsed)
		}
		if previous != nil && cache.entries[path] != previous {
			t.Fatal("rehashed a stable revision")
		}
	}
}

type softwareRewriteWriter struct {
	http.ResponseWriter
	rewrite func()
}

func (w *softwareRewriteWriter) Write(p []byte) (int, error) {
	if w.rewrite != nil {
		w.rewrite()
		w.rewrite = nil
	}
	return w.ResponseWriter.Write(p)
}

func TestSoftwareDownloadRejectsMidstreamRewrite(t *testing.T) {
	s := softwareFixture(t)
	const name = "fixture.zip"
	original := bytes.Repeat([]byte{'a'}, softwareBlockSize+64)
	addSoftware(t, s, name, string(original))
	path := filepath.Join(s.config.SoftwareDir, name)
	before, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	url := fmt.Sprintf("/software/v1/package?path=%s&sha256=%x", name, sha256.Sum256(original))
	rewrite := func() error {
		f, err := os.OpenFile(path, os.O_WRONLY, 0)
		if err != nil {
			return err
		}
		_, err = f.WriteAt([]byte{'b'}, softwareBlockSize+10)
		closeErr := f.Close()
		if err != nil {
			return err
		}
		if closeErr != nil {
			return closeErr
		}
		return os.Chtimes(path, before.ModTime(), before.ModTime())
	}
	wrote := make(chan error, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		s.Handler().ServeHTTP(&softwareRewriteWriter{w, func() { wrote <- rewrite() }}, r)
	}))
	defer server.Close()
	req, err := http.NewRequest("GET", server.URL+url, nil)
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Authorization", "Bearer "+s.softwareToken())
	response, err := server.Client().Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	body, err := io.ReadAll(response.Body)
	if writeErr := <-wrote; writeErr != nil {
		t.Fatal(writeErr)
	}
	if err == nil || response.StatusCode != 200 || response.ContentLength != int64(len(original)) ||
		len(body) > softwareBlockSize || !bytes.Equal(body, original[:len(body)]) {
		t.Fatalf("changed block was sent or transfer completed: status=%d bytes=%d err=%v", response.StatusCode, len(body), err)
	}
	mustCode(t, request(s, "GET", url, s.softwareToken(), nil), 409)
}

func TestSoftwareDownloadVerifiesRanges(t *testing.T) {
	content := bytes.Repeat([]byte{'a'}, softwareBlockSize+64)
	digest := softwareDigest{blocks: [][sha256.Size]byte{
		sha256.Sum256(content[:softwareBlockSize]), sha256.Sum256(content[softwareBlockSize:]),
	}}
	readRange := func(offset int64, n int) ([]byte, error) {
		reader := verifiedSoftwareDownload(context.Background(), bytes.NewReader(content), int64(len(content)), digest)
		if _, err := reader.Seek(offset, io.SeekStart); err != nil {
			t.Fatal(err)
		}
		return io.ReadAll(io.LimitReader(reader, int64(n)))
	}
	data, err := readRange(softwareBlockSize-4, 8)
	if err != nil || len(data) != 8 {
		t.Fatal("valid cross-block range failed", err)
	}
	content[softwareBlockSize+1] = 'b'
	data, err = readRange(softwareBlockSize+40, 2)
	if err == nil || len(data) != 0 {
		t.Fatal("range from a changed block was supplied")
	}
}

func TestSoftwareDigestReuseAndInvalidation(t *testing.T) {
	s := softwareFixture(t)
	name := "fixture.zip"
	addSoftware(t, s, name, "one")
	manifest := "/software/v1/manifest?os=ubuntu&version=24.04&arch=amd64"
	get := func(path string, code int) string {
		t.Helper()
		w := request(s, "GET", path, s.softwareToken(), nil)
		mustCode(t, w, code)
		return w.Body.String()
	}
	original := fmt.Sprintf("%x", sha256.Sum256([]byte("one")))
	first := get(manifest, 200)
	if !strings.Contains(first, original) {
		t.Fatal("first manifest did not hash the file")
	}
	path := filepath.Join(s.config.SoftwareDir, name)
	entry := s.softwareHashes.entries[name]
	download := "/software/v1/package?path=" + name + "&sha256=" + original
	if body := get(download, 200); body != "one" {
		t.Fatal("unexpected file content")
	}
	get(manifest, 200)
	if s.softwareHashes.entries[name] != entry {
		t.Fatal("repeated requests rebuilt an unchanged digest")
	}

	before, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	addSoftware(t, s, name, "two")
	if err := os.Chtimes(path, before.ModTime(), before.ModTime()); err != nil {
		t.Fatal(err)
	}
	get(download, 409)
	if !strings.Contains(get(manifest, 200), fmt.Sprintf("%x", sha256.Sum256([]byte("two")))) {
		t.Fatal("same-size in-place change with restored modification time retained its old digest")
	}
	// Preserve size and timestamp on a distinct file identity as well.
	newFile := filepath.Join(s.config.SoftwareDir, ".staged")
	if err := os.WriteFile(newFile, []byte("six"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chtimes(newFile, before.ModTime(), before.ModTime()); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(newFile, path); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(get(manifest, 200), fmt.Sprintf("%x", sha256.Sum256([]byte("six")))) {
		t.Fatal("atomic replacement retained the previous digest")
	}
}

type softwareWaitContext struct {
	context.Context
	waiting chan struct{}
}

func (c softwareWaitContext) Done() <-chan struct{} {
	close(c.waiting)
	return c.Context.Done()
}

func TestSoftwareDigestCancellation(t *testing.T) {
	path := filepath.Join(t.TempDir(), "fixture")
	if err := os.WriteFile(path, []byte("one"), 0600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	var cache softwareDigestCache
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := cache.sum(ctx, path, f, 3); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled scan: %v", err)
	}
	if err := readSoftwareBlock(ctx, strings.NewReader("fixture"), make([]byte, 1), 0); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled read: %v", err)
	}
	revision, err := softwareFileRevision(f)
	if err != nil {
		t.Fatal(err)
	}
	if !revision.cacheOK {
		t.Skip("filesystem uses uncached hashing")
	}
	inflight := &softwareDigestEntry{revision: revision, ready: make(chan struct{})}
	cache.entries = map[string]*softwareDigestEntry{path: inflight}
	stable := time.Unix(0, revision.change).Add(time.Minute)
	ctx, cancel = context.WithCancel(context.Background())
	waiting := make(chan struct{})
	finished := make(chan error, 1)
	go func() {
		_, err := cache.sumAt(softwareWaitContext{ctx, waiting}, path, f, 3, stable)
		finished <- err
	}()
	<-waiting
	cancel()
	if err := <-finished; !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled waiter: %v", err)
	}
	if cache.entries[path] != inflight {
		t.Fatal("waiter discarded the shared scan")
	}
	// A disconnected hash owner must not poison a matching waiter's retry.
	ctx, cancel = context.WithCancel(context.Background())
	defer cancel()
	waiting = make(chan struct{})
	go func() {
		_, err := cache.sumAt(softwareWaitContext{ctx, waiting}, path, f, 3, stable)
		finished <- err
	}()
	<-waiting
	cache.mu.Lock()
	delete(cache.entries, path)
	inflight.err = context.Canceled
	close(inflight.ready)
	cache.mu.Unlock()
	if err := <-finished; err != nil {
		t.Fatal(err)
	}
}
