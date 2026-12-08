//go:build !linux

package center

import "os"

// Windows ChangeTime can be identical across separate writes to the same file.
// Platforms without a trustworthy revision must hash the bytes on each request.
func softwareChangeTime(_ *os.File, _ os.FileInfo) (int64, bool) { return 0, false }
