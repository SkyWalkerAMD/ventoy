package center

import (
	"errors"
	"fmt"
	"slices"
	"strings"
)

// StoragePlan is an explicit destructive layout, bound to the inventoried
// serials rather than kernel names or a historical disk-number selection.
// Absence retains the existing single-disk behavior.
type StoragePlan struct {
	Mode        string   `json:"mode"`
	DiskSerials []string `json:"disk_serials"`
}

const storageRAID1LVM = "raid1-lvm"
const storageSingleRebuild = "single-rebuild"
const storageBIOSRAIDIMSM = "bios-raid-imsm"

func existingStorage(reason string) bool {
	switch reason {
	case "Existing LVM/RAID: prepare storage separately", "Existing LVM or RAID", "Active RAID or LVM", "Active swap":
		return true
	}
	return false
}

func raidPlan(plan *StoragePlan) bool { return plan != nil && plan.Mode == storageRAID1LVM }

func biosRAIDPlan(plan *StoragePlan) bool { return plan != nil && plan.Mode == storageBIOSRAIDIMSM }

func rebuildInstaller(p Profile) bool { return raidInstaller(p) || p.Installer == "ubiquity" }

// An omitted value keeps already-created jobs on their historical ext4 layout.
// This allowlist also prevents template/recipe injection through the API.
func linuxFilesystem(value string) (string, error) {
	switch value {
	case "", "ext4":
		return "ext4", nil
	case "xfs":
		return "xfs", nil
	default:
		return "", errors.New("Linux filesystem must be ext4 or xfs")
	}
}

// Resolve a new installation's default before storing its authorization. Stored
// jobs use linuxFilesystem instead so a release cannot change their layout.
func newLinuxFilesystem(value, osName string) (string, error) {
	if value == "" {
		switch osName {
		case "rhel", "centos", "rocky", "almalinux":
			value = "xfs"
		}
	}
	return linuxFilesystem(value)
}

func validateStorageShape(plan *StoragePlan) error {
	if plan == nil {
		return nil
	}
	switch plan.Mode {
	case storageRAID1LVM:
		if len(plan.DiskSerials) != 2 || plan.DiskSerials[0] == plan.DiskSerials[1] {
			return errors.New("RAID1 + LVM requires exactly two different disk serials")
		}
	case storageSingleRebuild:
		if len(plan.DiskSerials) != 1 {
			return errors.New("A single-disk rebuild requires exactly one disk serial")
		}
	case storageBIOSRAIDIMSM:
		if len(plan.DiskSerials) < 3 || len(plan.DiskSerials) > 17 {
			return errors.New("BIOS IMSM RAID requires one volume identity and at least two member serials")
		}
		if !strings.HasPrefix(plan.DiskSerials[0], "imsm:") || len(plan.DiskSerials[0]) <= len("imsm:") {
			return errors.New("BIOS IMSM RAID volume identity must start with imsm:")
		}
		members := plan.DiskSerials[1:]
		if !slices.IsSorted(members) {
			return errors.New("BIOS IMSM RAID member serials must be sorted")
		}
		seen := map[string]bool{plan.DiskSerials[0]: true}
		for _, member := range members {
			if strings.HasPrefix(member, "imsm:") || seen[member] {
				return errors.New("BIOS IMSM RAID member serials must be distinct physical disk serials")
			}
			seen[member] = true
		}
	default:
		return errors.New("Unknown storage rebuild mode")
	}
	for _, serial := range plan.DiskSerials {
		if !serialRE.MatchString(serial) {
			return errors.New("Invalid rebuild disk serial")
		}
	}
	return nil
}

func raidInstaller(p Profile) bool {
	return p.Installer == "autoinstall" || p.Installer == "preseed" || p.Installer == "kickstart"
}

func biosRAIDInstaller(p Profile) bool {
	if p.Installer == "autoinstall" {
		// Subiquity/Curtin added IMSM container and partitionable raid support after 20.04.
		return p.ID != "ubuntu-20.04"
	}
	return p.Installer == "preseed" || p.Installer == "kickstart"
}

func validateStoragePlan(plan *StoragePlan, disks []PXEDisk) error {
	if plan == nil {
		return nil
	}
	if err := validateStorageShape(plan); err != nil {
		return err
	}
	if plan.Mode == storageBIOSRAIDIMSM {
		volumeSerial := plan.DiskSerials[0]
		memberSerials := plan.DiskSerials[1:]
		var matched *PXEDisk
		for i := range disks {
			if disks[i].Serial != volumeSerial {
				continue
			}
			if matched != nil {
				return errors.New("Each rebuild target serial must match exactly one disk")
			}
			matched = &disks[i]
		}
		if matched == nil {
			return errors.New("BIOS IMSM RAID volume serial was not found in inventory")
		}
		if matched.Kind != storageBIOSRAIDIMSM {
			return errors.New("BIOS IMSM RAID target must be a verified IMSM volume")
		}
		if matched.Location != "internal" || matched.Size < 120000000000 {
			return errors.New("BIOS IMSM RAID volume must be internal and at least 120 GB")
		}
		if matched.Blocked != "" && !existingStorage(matched.Blocked) {
			return fmt.Errorf("BIOS IMSM RAID target cannot be selected: %s", matched.Blocked)
		}
		if !slices.Equal(matched.MemberSerials, memberSerials) {
			return errors.New("BIOS IMSM RAID member serials do not match inventory")
		}
		for _, memberSerial := range memberSerials {
			matches := 0
			for _, disk := range disks {
				if disk.Serial != memberSerial {
					continue
				}
				matches++
				if disk.Kind != "" || disk.Location != "internal" {
					return errors.New("BIOS IMSM RAID members must be verified internal physical disks")
				}
				if disk.Blocked != "" && disk.Blocked != "Unsupported storage metadata: isw_raid_member" {
					return fmt.Errorf("BIOS IMSM RAID member is unavailable: %s", disk.Blocked)
				}
			}
			if matches != 1 {
				return errors.New("Each BIOS IMSM RAID member serial must match exactly one physical disk")
			}
		}
		return nil
	}
	for _, serial := range plan.DiskSerials {
		if !serialRE.MatchString(serial) {
			return errors.New("Invalid rebuild disk serial")
		}
		matches := 0
		for _, disk := range disks {
			if disk.Serial != serial {
				continue
			}
			matches++
			if disk.Kind != "" {
				return errors.New("Physical disk rebuild cannot target a BIOS RAID volume")
			}
			if disk.Location != "internal" || disk.Size < 120000000000 {
				return errors.New("Rebuild targets must be internal disks of at least 120 GB")
			}
			// The eventual installer guard independently verifies full LVM/MD
			// membership before any destructive claim. Only a confirmed rebuild
			// may release selected old swap; mounts, external disks, ambiguous
			// identifiers and unknown blocks cannot be bypassed.
			if disk.Blocked != "" && !existingStorage(disk.Blocked) {
				return fmt.Errorf("Rebuild target cannot be selected: %s", disk.Blocked)
			}
		}
		if matches != 1 {
			return errors.New("Each rebuild target serial must match exactly one disk")
		}
	}
	return nil
}

func storageConfirmation(plan StoragePlan) string {
	if plan.Mode == storageSingleRebuild {
		return "ERASE REBUILD " + plan.DiskSerials[0]
	}
	if plan.Mode == storageBIOSRAIDIMSM {
		return "ERASE BIOSRAID " + strings.Join(plan.DiskSerials, " ")
	}
	// Only validated fixed-layout plans reach this function; member order also
	// identifies the primary boot disk and cannot silently change after yes.
	return "ERASE RAID1 " + plan.DiskSerials[0] + " " + plan.DiskSerials[1]
}

// similarDiskCapacity allows up to 10% capacity spread (e.g. 480 GB vs 512 GB,
// 960 GB vs 1 TB) using overflow-free integer arithmetic.
func similarDiskCapacity(a, b int64) bool {
	if a <= 0 || b <= 0 {
		return false
	}
	lo, hi := a, b
	if lo > hi {
		lo, hi = hi, lo
	}
	return hi-lo <= lo/10
}

// distinctOSPair detects the unambiguous "2 smallest OS SSDs + N much larger data
// disks" topology. The 3rd smallest disk must be strictly > 1.5x the larger OS
// disk (overflow-free: d3 - d2 > d2 / 2) so 3x identical disks never match.
func distinctOSPair(internalPhys []PXEDisk) (d1, d2 PXEDisk, skipped []PXEDisk, ok bool) {
	if len(internalPhys) < 3 {
		return d1, d2, nil, false
	}
	type indexedDisk struct {
		idx  int
		disk PXEDisk
	}
	ordered := make([]indexedDisk, len(internalPhys))
	for i, d := range internalPhys {
		ordered[i] = indexedDisk{idx: i, disk: d}
	}
	slices.SortFunc(ordered, func(a, b indexedDisk) int {
		if a.disk.Size != b.disk.Size {
			if a.disk.Size < b.disk.Size {
				return -1
			}
			return 1
		}
		return a.idx - b.idx
	})
	s0, s1, s2 := ordered[0], ordered[1], ordered[2]
	if !similarDiskCapacity(s0.disk.Size, s1.disk.Size) {
		return d1, d2, nil, false
	}
	if s2.disk.Size <= s1.disk.Size || s2.disk.Size-s1.disk.Size <= s1.disk.Size/2 {
		return d1, d2, nil, false
	}
	// Preserve original inventory ordering for the recommended OS pair.
	if s0.idx < s1.idx {
		d1, d2 = s0.disk, s1.disk
	} else {
		d1, d2 = s1.disk, s0.disk
	}
	skipped = make([]PXEDisk, 0, len(ordered)-2)
	for _, item := range ordered[2:] {
		skipped = append(skipped, item.disk)
	}
	return d1, d2, skipped, true
}

// recommendedStoragePlan automatically detects onboard Intel IMSM BIOS RAID vs
// bare internal disks and returns an advisory plan that still requires explicit
// operator yes confirmation on tty9 (never silent auto-erase).
func recommendedStoragePlan(inv PXEInventory, p Profile, policy string) (*StoragePlan, string) {
	if policy != pxeLocalSelection || !raidInstaller(p) || p.Desktop {
		return nil, ""
	}
	var biosVols []PXEDisk
	var internalPhys []PXEDisk
	hasUnknown := false
	hasOnboardRAIDMeta := false
	serialCount := map[string]int{}
	for _, d := range inv.Disks {
		if d.Serial != "" {
			serialCount[d.Serial]++
		}
		if d.Kind == storageBIOSRAIDIMSM {
			biosVols = append(biosVols, d)
			continue
		}
		if d.Kind != "" {
			hasUnknown = true
			continue
		}
		switch d.Location {
		case "internal":
			internalPhys = append(internalPhys, d)
			if strings.Contains(d.Blocked, "isw_raid_member") || strings.Contains(d.Blocked, "ddf_raid_member") {
				hasOnboardRAIDMeta = true
			}
		case "external":
			// External/USB disks never participate in or block RAID auto-detection.
		default:
			hasUnknown = true
		}
	}
	if len(biosVols) > 0 {
		if len(biosVols) > 1 {
			return nil, "Multiple BIOS RAID volumes detected; select target manually."
		}
		if hasUnknown {
			return nil, "BIOS RAID detected alongside unverified storage; select target manually."
		}
		if !biosRAIDInstaller(p) {
			return nil, "BIOS IMSM RAID detected, but this OS profile does not support automatic BIOS RAID."
		}
		if p.Installer == "autoinstall" && inv.Firmware != "uefi" {
			return nil, "BIOS IMSM RAID detected, but Ubuntu automatic BIOS RAID requires UEFI firmware."
		}
		vol := biosVols[0]
		plan := &StoragePlan{
			Mode:        storageBIOSRAIDIMSM,
			DiskSerials: append([]string{vol.Serial}, vol.MemberSerials...),
		}
		if err := validateStoragePlan(plan, inv.Disks); err != nil {
			return nil, "BIOS RAID detected, but target is not eligible for automatic selection."
		}
		if len(internalPhys) != len(vol.MemberSerials) {
			return nil, "BIOS RAID detected with additional internal disk(s); select target manually."
		}
		memberSet := map[string]bool{}
		for _, m := range vol.MemberSerials {
			memberSet[m] = true
		}
		for _, d := range internalPhys {
			if !memberSet[d.Serial] {
				return nil, "BIOS RAID detected with additional internal disk(s); select target manually."
			}
		}
		return plan, "Onboard Intel IMSM BIOS RAID detected; will preserve RAID metadata."
	}
	if hasUnknown {
		return nil, "Unverified or unknown-location storage detected; select target manually."
	}
	if hasOnboardRAIDMeta {
		return nil, "Onboard RAID metadata detected without a healthy logical volume; check BIOS RAID settings."
	}
	if len(internalPhys) == 1 {
		return nil, ""
	}
	if len(internalPhys) == 0 {
		return nil, ""
	}
	var d1, d2 PXEDisk
	var dataDiskCount int
	if len(internalPhys) == 2 {
		d1, d2 = internalPhys[0], internalPhys[1]
	} else {
		var skipped []PXEDisk
		var ok bool
		d1, d2, skipped, ok = distinctOSPair(internalPhys)
		if !ok {
			return nil, fmt.Sprintf("No onboard BIOS RAID detected (%d internal disks found without a unique smallest OS pair; select target manually).", len(internalPhys))
		}
		dataDiskCount = len(skipped)
	}
	if d1.Serial == "" || d2.Serial == "" || d1.Serial == d2.Serial ||
		strings.HasPrefix(d1.Serial, "imsm:") || strings.HasPrefix(d2.Serial, "imsm:") ||
		serialCount[d1.Serial] != 1 || serialCount[d2.Serial] != 1 {
		return nil, "No onboard BIOS RAID detected (candidate OS pair lacks distinct verified serials)."
	}
	plan := &StoragePlan{
		Mode:        storageRAID1LVM,
		DiskSerials: []string{d1.Serial, d2.Serial},
	}
	if err := validateStoragePlan(plan, inv.Disks); err != nil {
		return nil, "No onboard BIOS RAID detected (candidate OS pair is not eligible for automatic software RAID1)."
	}
	if len(internalPhys) == 2 && !similarDiskCapacity(d1.Size, d2.Size) {
		return nil, "No onboard BIOS RAID detected (2 internal disks differ in capacity by >10%; select manually or press r for RAID1 + LVM)."
	}
	if dataDiskCount > 0 {
		return plan, fmt.Sprintf("No onboard BIOS RAID detected; 2 smallest matching OS disks eligible for software RAID1 + LVM (%d larger data disk(s) left untouched).", dataDiskCount)
	}
	return plan, "No onboard BIOS RAID detected; 2 matching internal disks eligible for automatic software RAID1 + LVM."
}
