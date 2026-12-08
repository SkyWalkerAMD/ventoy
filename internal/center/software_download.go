package center

import (
	"context"
	"crypto/sha256"
	"errors"
	"io"
	"sync/atomic"
)

// A distributor can update an open file in place. Only copy bytes to the HTTP
// response after checking a whole block in a private buffer. This also covers
// byte-range requests, including ranges starting in the middle of a block.
type softwareDownload struct {
	ctx    context.Context
	source *io.SectionReader
	digest softwareDigest
	block  int64
	buffer []byte
	failed atomic.Bool
}

func verifiedSoftwareDownload(ctx context.Context, f io.ReaderAt, size int64, digest softwareDigest) *softwareDownload {
	return &softwareDownload{ctx: ctx, source: io.NewSectionReader(f, 0, size), digest: digest, block: -1,
		buffer: make([]byte, min(size, softwareBlockSize))}
}

func (d *softwareDownload) checkBlock(index int64) error {
	if d.block == index {
		return nil
	}
	d.block = -1
	offset := index * softwareBlockSize
	block := d.buffer[:min(d.source.Size()-offset, softwareBlockSize)]
	if err := readSoftwareBlock(d.ctx, d.source, block, offset); err != nil {
		d.failed.Store(true)
		return err
	}
	if sha256.Sum256(block) != d.digest.blocks[index] {
		d.failed.Store(true)
		return errors.New("software changed during download")
	}
	d.block = index
	return nil
}

func (d *softwareDownload) Seek(offset int64, whence int) (int64, error) {
	return d.source.Seek(offset, whence)
}

func (d *softwareDownload) Read(p []byte) (int, error) {
	offset, err := d.source.Seek(0, io.SeekCurrent)
	if err != nil {
		return 0, err
	}
	if offset >= d.source.Size() {
		return 0, io.EOF
	}
	if err := d.checkBlock(offset / softwareBlockSize); err != nil {
		return 0, err
	}
	start := offset % softwareBlockSize
	length := min(int64(len(p)), softwareBlockSize-start, d.source.Size()-offset)
	n := copy(p, d.buffer[start:start+length])
	_, err = d.source.Seek(int64(n), io.SeekCurrent)
	return n, err
}
