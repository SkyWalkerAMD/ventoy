package center

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"sync"
	"time"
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
	digest   softwareDigest
	err      error
}

type softwareDigestCache struct {
	mu      sync.Mutex
	entries map[string]*softwareDigestEntry
	blocks  int64
}

const softwareBlockSize = 1 << 20

func softwareBlockCount(size int64) int64 { return (size + softwareBlockSize - 1) / softwareBlockSize }

type softwareDigest struct {
	sum    string
	blocks [][sha256.Size]byte
}

func readSoftwareBlock(ctx context.Context, f io.ReaderAt, p []byte, offset int64) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	n, err := f.ReadAt(p, offset)
	if n != len(p) {
		if err != nil {
			return err
		}
		return io.ErrUnexpectedEOF
	}
	return nil
}

func hashSoftwareFile(ctx context.Context, f *os.File, revision softwareRevision) (softwareDigest, error) {
	var digest softwareDigest
	hash := sha256.New()
	size := revision.info.Size()
	digest.blocks = make([][sha256.Size]byte, 0, softwareBlockCount(size))
	buffer := make([]byte, min(size, softwareBlockSize))
	for offset := int64(0); offset < size; offset += softwareBlockSize {
		block := buffer[:min(size-offset, softwareBlockSize)]
		if err := readSoftwareBlock(ctx, f, block, offset); err != nil {
			return softwareDigest{}, err
		}
		hash.Write(block)
		digest.blocks = append(digest.blocks, sha256.Sum256(block))
	}
	after, err := softwareFileRevision(f)
	if err != nil || !revision.matches(after) {
		return softwareDigest{}, errors.New("software changed while hashing")
	}
	digest.sum = hex.EncodeToString(hash.Sum(nil))
	return digest, nil
}

// A manifest and all downloads share the digest of the same open-file revision.
// Platforms without a reliable revision rehash the open file for each request.
func (c *softwareDigestCache) sum(ctx context.Context, name string, f *os.File, size int64) (softwareDigest, error) {
	return c.sumAt(ctx, name, f, size, time.Now())
}

func (c *softwareDigestCache) sumAt(ctx context.Context, name string, f *os.File, size int64, now time.Time) (softwareDigest, error) {
	for {
		if err := ctx.Err(); err != nil {
			return softwareDigest{}, err
		}
		r, err := softwareFileRevision(f)
		if err != nil || r.info.Size() != size || size <= 0 || size > softwareMaxFile {
			return softwareDigest{}, errors.New("invalid software size or file revision")
		}
		// Even local Linux filesystems can record rapid writes in the same
		// timestamp tick. Only admit a digest first read after that tick.
		if !r.cacheOK || now.Sub(time.Unix(0, r.change)) < 2*time.Second {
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
					return softwareDigest{}, ctx.Err()
				case <-entry.ready:
				}
				current, err := softwareFileRevision(f)
				if err != nil || !r.matches(current) {
					return softwareDigest{}, errors.New("software changed while waiting for digest")
				}
			}
			// The request that won the hash may have disconnected independently.
			if errors.Is(entry.err, context.Canceled) || errors.Is(entry.err, context.DeadlineExceeded) {
				continue
			}
			return entry.digest, entry.err
		}
		blocks := softwareBlockCount(size)
		// Bound the block digests of completed and in-progress cache entries to 32 MiB.
		if c.entries == nil || len(c.entries) >= 20000 || c.blocks+blocks > (32<<20)/sha256.Size {
			c.entries = make(map[string]*softwareDigestEntry)
			c.blocks = 0
		} else if entry != nil {
			c.blocks -= softwareBlockCount(entry.revision.info.Size())
		}
		entry = &softwareDigestEntry{revision: r, ready: make(chan struct{})}
		c.entries[name] = entry
		c.blocks += blocks
		c.mu.Unlock()

		entry.digest, entry.err = hashSoftwareFile(ctx, f, r)
		c.mu.Lock()
		if entry.err != nil && c.entries[name] == entry {
			delete(c.entries, name)
			c.blocks -= blocks
		}
		close(entry.ready)
		c.mu.Unlock()
		return entry.digest, entry.err
	}
}
