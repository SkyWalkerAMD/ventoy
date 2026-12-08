package center

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"sync"
)

type softwareRevision struct {
	info    os.FileInfo
	change  int64
	cacheOK bool
}

func softwareFileRevision(f *os.File) (softwareRevision, error) {
	info, err := f.Stat()
	if err != nil {
		return softwareRevision{}, err
	}
	change, ok := softwareChangeTime(f, info)
	return softwareRevision{info: info, change: change, cacheOK: ok}, nil
}

func (a softwareRevision) matches(b softwareRevision) bool {
	return a.cacheOK == b.cacheOK && a.change == b.change && a.info.Size() == b.info.Size() &&
		a.info.ModTime().Equal(b.info.ModTime()) && os.SameFile(a.info, b.info)
}

type softwareDigestEntry struct {
	revision softwareRevision
	ready    chan struct{}
	digest   string
	err      error
}

type softwareDigestCache struct {
	mu      sync.Mutex
	entries map[string]*softwareDigestEntry
}

type softwareHashReader struct {
	ctx context.Context
	src io.Reader
}

func (r softwareHashReader) Read(p []byte) (int, error) {
	if err := r.ctx.Err(); err != nil {
		return 0, err
	}
	return r.src.Read(p)
}

func hashSoftwareFile(ctx context.Context, f *os.File, revision softwareRevision) (string, error) {
	hash := sha256.New()
	reader := io.NewSectionReader(f, 0, revision.info.Size()+1)
	n, err := io.Copy(hash, softwareHashReader{ctx, reader})
	if err != nil {
		return "", err
	}
	after, err := softwareFileRevision(f)
	if err != nil || n != revision.info.Size() || !revision.matches(after) {
		return "", errors.New("software changed while hashing")
	}
	return hex.EncodeToString(hash.Sum(nil)), nil
}

// A manifest and all downloads share the digest of the same open-file revision.
// Filesystems without a change timestamp use the fully verified cold path.
func (c *softwareDigestCache) sum(ctx context.Context, name string, f *os.File, size int64) (string, error) {
	for {
		if err := ctx.Err(); err != nil {
			return "", err
		}
		r, err := softwareFileRevision(f)
		if err != nil || r.info.Size() != size || size <= 0 || size > softwareMaxFile {
			return "", errors.New("invalid software size or file revision")
		}
		if !r.cacheOK {
			return hashSoftwareFile(ctx, f, r)
		}
		c.mu.Lock()
		entry := c.entries[name]
		if entry != nil && entry.revision.matches(r) {
			c.mu.Unlock()
			select {
			case <-entry.ready:
			default:
				select {
				case <-ctx.Done():
					return "", ctx.Err()
				case <-entry.ready:
				}
				current, err := softwareFileRevision(f)
				if err != nil || !r.matches(current) {
					return "", errors.New("software changed while waiting for digest")
				}
			}
			// The request that won the hash may have disconnected independently.
			if errors.Is(entry.err, context.Canceled) || errors.Is(entry.err, context.DeadlineExceeded) {
				continue
			}
			return entry.digest, entry.err
		}
		if c.entries == nil || len(c.entries) >= 20000 {
			c.entries = make(map[string]*softwareDigestEntry)
		}
		entry = &softwareDigestEntry{revision: r, ready: make(chan struct{})}
		c.entries[name] = entry
		c.mu.Unlock()

		entry.digest, entry.err = hashSoftwareFile(ctx, f, r)
		c.mu.Lock()
		if entry.err != nil && c.entries[name] == entry {
			delete(c.entries, name)
		}
		close(entry.ready)
		c.mu.Unlock()
		return entry.digest, entry.err
	}
}
