package center

import (
	"os"
	"syscall"
)

func softwareChangeTime(f *os.File, info os.FileInfo) (int64, bool) {
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return 0, false
	}
	change := stat.Ctim.Nano()
	var fs syscall.Statfs_t
	if syscall.Fstatfs(int(f.Fd()), &fs) != nil {
		return change, false
	}
	// These local filesystems maintain inode ctime independently of mtime.
	// Network, FUSE, FAT and layered mounts may expose weaker timestamps.
	switch uint32(fs.Type) {
	case 0xef53, 0x58465342, 0x9123683e, 0x01021994: // ext, XFS, Btrfs, tmpfs
		return change, true
	}
	return change, false
}
