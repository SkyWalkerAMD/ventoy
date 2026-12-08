package center

import (
	"os"
	"syscall"
	"unsafe"
)

var getSoftwareFileInfo = syscall.NewLazyDLL("kernel32.dll").NewProc("GetFileInformationByHandleEx")

func softwareChangeTime(f *os.File, _ os.FileInfo) (int64, bool) {
	// FILE_BASIC_INFO reports metadata change time even when LastWriteTime is restored.
	var basic struct {
		Creation, Access, Write, Change int64
		Attributes, Padding             uint32
	}
	ok, _, _ := getSoftwareFileInfo.Call(f.Fd(), 0, uintptr(unsafe.Pointer(&basic)), unsafe.Sizeof(basic))
	return basic.Change, ok != 0 && basic.Change != 0
}
