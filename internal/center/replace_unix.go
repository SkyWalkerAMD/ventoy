//go:build !windows

package center

import (
	"os"
	"path/filepath"
)

func replaceSnapshot(source, target string) (bool, error) {
	if err := os.Rename(source, target); err != nil {
		return false, err
	}
	return true, syncParent(target)
}

func publishInitialFile(source, target string) error {
	if err := os.Link(source, target); err != nil {
		return err
	}
	return syncParent(target)
}

func syncParent(target string) error {
	dir, err := os.Open(filepath.Dir(target))
	if err != nil {
		return err
	}
	defer dir.Close()
	return dir.Sync()
}
