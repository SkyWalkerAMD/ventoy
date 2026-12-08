//go:build !linux && !windows

package center

import "os"

func softwareChangeTime(_ *os.File, _ os.FileInfo) (int64, bool) { return 0, false }
