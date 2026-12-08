package center

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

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
	if _, err := (softwareHashReader{ctx, strings.NewReader("fixture")}).Read(make([]byte, 1)); !errors.Is(err, context.Canceled) {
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
	ctx, cancel = context.WithCancel(context.Background())
	waiting := make(chan struct{})
	finished := make(chan error, 1)
	go func() {
		_, err := cache.sum(softwareWaitContext{ctx, waiting}, path, f, 3)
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
		_, err := cache.sum(softwareWaitContext{ctx, waiting}, path, f, 3)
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
