package center

import (
	"context"
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
	"testing"
)

func TestWindowsSoftwareDigestIgnoresIdenticalCachedMetadata(t *testing.T) {
	path := filepath.Join(t.TempDir(), "release")
	if err := os.WriteFile(path, []byte("two"), 0600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	revision, err := softwareFileRevision(f)
	if err != nil {
		t.Fatal(err)
	}
	// A rapid same-size rewrite can leave every observed metadata field equal.
	// Recreate that cache state deterministically, independently of clock ticks.
	ready := make(chan struct{})
	close(ready)
	cache := softwareDigestCache{entries: map[string]*softwareDigestEntry{
		path: {revision: revision, ready: ready, digest: softwareDigest{sum: fmt.Sprintf("%x", sha256.Sum256([]byte("one")))}},
	}}
	got, err := cache.sum(context.Background(), path, f, 3)
	want := fmt.Sprintf("%x", sha256.Sum256([]byte("two")))
	if err != nil || got.sum != want {
		t.Fatalf("digest after metadata collision = %q, %v; want %q", got.sum, err, want)
	}
}
