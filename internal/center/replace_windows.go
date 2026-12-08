package center

import (
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"
)

var moveFileEx = syscall.NewLazyDLL("kernel32.dll").NewProc("MoveFileExW")

func windowsPath(path string) (*uint16, error) {
	p, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	if !strings.HasPrefix(p, `\\?\`) {
		if strings.HasPrefix(p, `\\`) {
			p = `\\?\UNC\` + p[2:]
		} else {
			p = `\\?\` + p
		}
	}
	return syscall.UTF16PtrFromString(p)
}

func replaceSnapshot(source, target string) (bool, error) {
	err := moveSnapshot(source, target, 0x1|0x8) // REPLACE_EXISTING | WRITE_THROUGH
	return err == nil, err
}

func publishInitialFile(source, target string) error {
	return moveSnapshot(source, target, 0x8) // WRITE_THROUGH, fail if target exists
}

func moveSnapshot(source, target string, flags uintptr) error {
	src, err := windowsPath(source)
	if err != nil {
		return err
	}
	dst, err := windowsPath(target)
	if err != nil {
		return err
	}
	ok, _, callErr := moveFileEx.Call(uintptr(unsafe.Pointer(src)), uintptr(unsafe.Pointer(dst)), flags)
	if ok == 0 {
		return callErr
	}
	return nil
}
