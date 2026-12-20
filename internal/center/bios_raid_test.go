package center

import (
	"bytes"
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func biosRAIDInventory(firmware string) PXEInventory {
	return PXEInventory{
		Version:  pxeInventoryVersion,
		MAC:      "52:54:00:44:55:66",
		Firmware: firmware,
		Disks: []PXEDisk{
			{
				Name:          "md126",
				Serial:        "imsm:1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809",
				Model:         "Intel IMSM RAID1 (md126; members: MEMBER-A,MEMBER-B)",
				Size:          456092811264,
				Location:      "internal",
				Kind:          storageBIOSRAIDIMSM,
				MemberSerials: []string{"MEMBER-A", "MEMBER-B"},
			},
			{
				Name:     "sda",
				Serial:   "MEMBER-A",
				Model:    "SSD-A",
				Size:     480103981056,
				Location: "internal",
				Blocked:  "Unsupported storage metadata: isw_raid_member",
			},
			{
				Name:     "sdb",
				Serial:   "MEMBER-B",
				Model:    "SSD-B",
				Size:     480103981056,
				Location: "internal",
				Blocked:  "Unsupported storage metadata: isw_raid_member",
			},
			{
				Name:     "sdc",
				Serial:   "USB-KEEP",
				Model:    "USB-DISK",
				Size:     480103981056,
				Location: "external",
				Blocked:  "External disk or unverified internal connection",
			},
		},
	}
}

func TestBIOSRAIDInventoryAndShapeValidation(t *testing.T) {
	inv := biosRAIDInventory("uefi")
	if err := validateInventory(&inv); err != nil {
		t.Fatal(err)
	}
	for _, mutate := range []struct {
		name string
		fn   func(*PXEInventory)
	}{
		{"unknown-kind", func(i *PXEInventory) { i.Disks[0].Kind = "bogus" }},
		{"unsorted-members", func(i *PXEInventory) { i.Disks[0].MemberSerials = []string{"MEMBER-B", "MEMBER-A"} }},
		{"duplicate-members", func(i *PXEInventory) { i.Disks[0].MemberSerials = []string{"MEMBER-A", "MEMBER-A"} }},
		{"single-member", func(i *PXEInventory) { i.Disks[0].MemberSerials = []string{"MEMBER-A"} }},
		{"imsm-as-member", func(i *PXEInventory) { i.Disks[0].MemberSerials = []string{"MEMBER-A", "imsm:deadbeef"} }},
		{"physical-with-members", func(i *PXEInventory) { i.Disks[1].MemberSerials = []string{"MEMBER-A", "MEMBER-B"} }},
	} {
		t.Run(mutate.name, func(t *testing.T) {
			bad := biosRAIDInventory("uefi")
			mutate.fn(&bad)
			if validateInventory(&bad) == nil {
				t.Fatalf("accepted invalid BIOS RAID inventory: %s", mutate.name)
			}
		})
	}

	validPlan := StoragePlan{
		Mode:        storageBIOSRAIDIMSM,
		DiskSerials: []string{"imsm:1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809", "MEMBER-A", "MEMBER-B"},
	}
	if err := validateStoragePlan(&validPlan, inv.Disks); err != nil {
		t.Fatal(err)
	}
	for _, mutate := range []struct {
		name string
		fn   func(*StoragePlan, *PXEInventory)
	}{
		{"missing-imsm-prefix", func(p *StoragePlan, _ *PXEInventory) { p.DiskSerials[0] = "1a2b3c4d" }},
		{"unsorted-plan-members", func(p *StoragePlan, _ *PXEInventory) { p.DiskSerials = []string{p.DiskSerials[0], "MEMBER-B", "MEMBER-A"} }},
		{"missing-member-in-plan", func(p *StoragePlan, _ *PXEInventory) { p.DiskSerials = []string{p.DiskSerials[0], "MEMBER-A"} }},
		{"extra-member-in-plan", func(p *StoragePlan, _ *PXEInventory) { p.DiskSerials = []string{p.DiskSerials[0], "MEMBER-A", "MEMBER-B", "MEMBER-C"} }},
		{"degraded-volume", func(_ *StoragePlan, i *PXEInventory) { i.Disks[0].Blocked = "BIOS RAID volume is degraded or inactive" }},
		{"mounted-volume", func(_ *StoragePlan, i *PXEInventory) { i.Disks[0].Blocked = "Mounted disk" }},
		{"small-volume", func(_ *StoragePlan, i *PXEInventory) { i.Disks[0].Size = 100000000000 }},
		{"external-member", func(_ *StoragePlan, i *PXEInventory) { i.Disks[1].Location = "external" }},
		{"mounted-member", func(_ *StoragePlan, i *PXEInventory) { i.Disks[1].Blocked = "Mounted disk" }},
		{"wrong-kind", func(_ *StoragePlan, i *PXEInventory) { i.Disks[0].Kind = "" }},
	} {
		t.Run(mutate.name, func(t *testing.T) {
			p := validPlan
			p.DiskSerials = append([]string(nil), validPlan.DiskSerials...)
			i := biosRAIDInventory("uefi")
			mutate.fn(&p, &i)
			if validateStoragePlan(&p, i.Disks) == nil {
				t.Fatalf("accepted unsafe BIOS RAID plan: %s", mutate.name)
			}
		})
	}
	// Physical rebuild / software RAID1 must never target a BIOS RAID volume.
	for _, plan := range []StoragePlan{
		{Mode: storageSingleRebuild, DiskSerials: []string{validPlan.DiskSerials[0]}},
		{Mode: storageRAID1LVM, DiskSerials: []string{validPlan.DiskSerials[0], "MEMBER-A"}},
		{Mode: storageRAID1LVM, DiskSerials: []string{"MEMBER-A", "MEMBER-B"}},
	} {
		if validateStoragePlan(&plan, inv.Disks) == nil {
			t.Fatalf("accepted wrong mode for BIOS RAID / isw_raid_member: %+v", plan)
		}
	}
}

func TestBIOSRAIDNeverAutoErases(t *testing.T) {
	inv := biosRAIDInventory("uefi")
	// Even with only a single BIOS RAID volume entry (no other internal disks),
	// automaticPXEDisk must refuse silent erase and require local tty9 confirmation.
	sole := PXEInventory{
		Version:  pxeInventoryVersion,
		MAC:      inv.MAC,
		Firmware: "uefi",
		Disks:    []PXEDisk{inv.Disks[0]},
	}
	for _, cur := range []PXEInventory{inv, sole} {
		auto, err := automaticPXEDisk(cur, pxeLocalSelection)
		if err != nil || auto != "" {
			t.Fatalf("BIOS RAID must never auto-select under local selection: auto=%q err=%v", auto, err)
		}
		if _, err := automaticPXEDisk(cur, pxeSingleInternal); err == nil {
			t.Fatal("BIOS RAID must be rejected under single-internal without confirmation")
		}
		if err := eligibleDisk(cur, inv.Disks[0].Serial); err == nil {
			t.Fatal("eligibleDisk accepted BIOS RAID without StoragePlan")
		}
	}
}

func TestPXEBIOSRAIDAuthorization(t *testing.T) {
	for _, tc := range []struct {
		profile  string
		firmware string
		wantCode int
	}{
		{"ubuntu-20.04", "uefi", 409},
		{"ubuntu-22.04", "uefi", 200},
		{"ubuntu-22.04", "bios", 409},
		{"ubuntu-24.04", "uefi", 200},
		{"ubuntu-26.04", "uefi", 200},
		{"rocky-9", "uefi", 200},
		{"rocky-9", "bios", 200},
		{"debian-12", "uefi", 200},
		{"debian-12", "bios", 200},
		{"ubuntu-22.04-desktop", "uefi", 409},
	} {
		t.Run(tc.profile+"-"+tc.firmware, func(t *testing.T) {
			s, e := pxeFixture(t, tc.profile)
			inv := biosRAIDInventory(tc.firmware)
			ticket := pxeTicket(t, s, e, inv)
			if ticket["automatic_disk"] != "" {
				t.Fatal("BIOS RAID volume was auto-selected without confirmation")
			}
			plan := StoragePlan{
				Mode:        storageBIOSRAIDIMSM,
				DiskSerials: []string{inv.Disks[0].Serial, "MEMBER-A", "MEMBER-B"},
			}
			body := map[string]any{
				"ticket":       ticket["ticket"],
				"disk_serial":  inv.Disks[0].Serial,
				"storage_plan": plan,
			}
			// Wrong confirmation formats must always be rejected without consuming valid state.
			for _, badConf := range []string{
				"",
				"yes",
				"ERASE " + inv.Disks[0].Serial,
				"ERASE REBUILD " + inv.Disks[0].Serial,
				"ERASE BIOSRAID " + inv.Disks[0].Serial + " MEMBER-B MEMBER-A",
				"ERASE BIOSRAID " + inv.Disks[0].Serial + " MEMBER-A",
			} {
				body["confirmation"] = badConf
				mustCode(t, request(s, "POST", "/pxe/"+e.ID+"/install", e.Token, body), 409)
			}
			body["confirmation"] = storageConfirmation(plan)
			res := request(s, "POST", "/pxe/"+e.ID+"/install", e.Token, body)
			mustCode(t, res, tc.wantCode)
			if tc.wantCode != 200 {
				return
			}
			var payload map[string]string
			if err := json.Unmarshal(res.Body.Bytes(), &payload); err != nil {
				t.Fatal(err)
			}
			if !strings.Contains(payload["preinstall"], "BIOS IMSM RAID scope verified") {
				t.Fatal("missing BIOS IMSM RAID guard in preinstall")
			}
			// One-use ticket cannot be replayed.
			mustCode(t, request(s, "POST", "/pxe/"+e.ID+"/install", e.Token, body), 409)
		})
	}
}

func TestBIOSRAIDInstallerFiles(t *testing.T) {
	vol := "imsm:1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809"
	for _, p := range profiles {
		if !biosRAIDInstaller(p) {
			if raidInstaller(p) {
				t.Run(p.ID+"-unsupported-rejected", func(t *testing.T) {
					s := installerRenderFixture(t, p)
					plan := &StoragePlan{Mode: storageBIOSRAIDIMSM, DiskSerials: []string{vol, "QA-FIRST", "QA-SECOND"}}
					job := PrivateJob{
						Job: Job{
							ID:         "biosraid-unsupported-reject",
							OS:         p.OS,
							Profile:    p.ID,
							PXEEntryID: "test",
							Machine:    Machine{Name: "QA-BIOSRAID", MAC: "52:54:00:25:02:01", DiskSerial: vol, Firmware: "uefi"},
						},
						Request: JobRequest{
							Username:     "user",
							PasswordHash: "$6$test$" + strings.Repeat("a", 86),
							StoragePlan:  plan,
						},
						Token: "fixture",
					}
					if _, err := s.renderFiles(job); err == nil {
						t.Fatalf("%s must reject BIOS IMSM RAID", p.ID)
					}
				})
			}
			continue
		}
		firmwares := []string{"uefi", "bios"}
		if p.Installer == "autoinstall" {
			firmwares = []string{"uefi"}
		}
		for _, firmware := range firmwares {
			t.Run(p.ID+"-"+firmware, func(t *testing.T) {
				s := installerRenderFixture(t, p)
				plan := &StoragePlan{Mode: storageBIOSRAIDIMSM, DiskSerials: []string{vol, "QA-FIRST", "QA-SECOND"}}
				job := PrivateJob{
					Job: Job{
						ID:         "biosraid-fixture",
						OS:         p.OS,
						Profile:    p.ID,
						PXEEntryID: "test",
						Machine:    Machine{Name: "QA-BIOSRAID", MAC: "52:54:00:25:02:01", DiskSerial: vol, Firmware: firmware},
					},
					Request: JobRequest{
						Username:     "user",
						PasswordHash: "$6$test$" + strings.Repeat("a", 86),
						StoragePlan:  plan,
					},
					Token: "fixture",
				}
				files, err := s.renderFiles(job)
				if err != nil {
					t.Fatal(err)
				}
				guard := files["preinstall.sh"]
				prepare := strings.Index(guard, "\nvc_storage_prepare\n")
				claim := strings.Index(guard, `{"state":"installing"}`)
				if claim < 0 || prepare < claim || strings.Count(guard, "\nvc_storage_prepare\n") != 1 {
					t.Fatal("BIOS RAID storage preparation must follow one-use claim exactly once")
				}
				if !strings.Contains(guard, "BIOS IMSM RAID scope verified") || strings.Contains(guard, "$disk2") {
					t.Fatal("BIOS RAID guard is missing or inherited two-disk software RAID")
				}
				if files["raid-installed.sh"] == "" || !strings.Contains(files["raid-installed.sh"], "Ventoy BIOS RAID:") {
					t.Fatal("missing BIOS RAID post-install verification script")
				}
				switch p.Installer {
				case "autoinstall":
					if !strings.Contains(guard, "bind_bios_raid") || !strings.Contains(files["user-data"], "- mdadm") {
						t.Fatal("Ubuntu BIOS RAID config missing bind_bios_raid or mdadm package")
					}
				case "kickstart":
					if !strings.Contains(guard, "ignoredisk --only-use=$disk,$vc_imsm_members_csv") ||
						!strings.Contains(guard, "clearpart --all --initlabel --disklabel=gpt --drives=$disk") ||
						!strings.Contains(files["kickstart.cfg"], "\nmdadm\n") {
						t.Fatal("Kickstart BIOS RAID layout or mdadm package missing")
					}
				case "preseed":
					if !strings.Contains(guard, "partman-md/device_remove_md boolean false") ||
						strings.Contains(guard, "partman-md/device_remove_md boolean true") ||
						!strings.Contains(files["preseed.cfg"], " mdadm ") {
						t.Fatal("Debian BIOS RAID preseed must preserve MD and install mdadm")
					}
				}
				if out := os.Getenv("VENTOY_TEST_OUTPUT"); out != "" {
					dir := filepath.Join(out, "bios-raid", p.ID, firmware)
					if err := os.MkdirAll(dir, 0700); err != nil {
						t.Fatal(err)
					}
					for name, body := range files {
						if !strings.Contains(name, "/") && !strings.HasSuffix(name, ".gz") {
							if err := os.WriteFile(filepath.Join(dir, name), []byte(body), 0600); err != nil {
								t.Fatal(err)
							}
						}
					}
				}
			})
		}
		if p.Installer == "autoinstall" {
			t.Run(p.ID+"-bios-rejected", func(t *testing.T) {
				s := installerRenderFixture(t, p)
				plan := &StoragePlan{Mode: storageBIOSRAIDIMSM, DiskSerials: []string{vol, "QA-FIRST", "QA-SECOND"}}
				job := PrivateJob{
					Job: Job{
						ID:         "biosraid-bios-reject",
						OS:         p.OS,
						Profile:    p.ID,
						PXEEntryID: "test",
						Machine:    Machine{Name: "QA-BIOSRAID", MAC: "52:54:00:25:02:01", DiskSerial: vol, Firmware: "bios"},
					},
					Request: JobRequest{
						Username:     "user",
						PasswordHash: "$6$test$" + strings.Repeat("a", 86),
						StoragePlan:  plan,
					},
					Token: "fixture",
				}
				if _, err := s.renderFiles(job); err == nil {
					t.Fatal("Ubuntu BIOS RAID on Legacy BIOS must be rejected")
				}
			})
		}
	}
}

func TestSimilarDiskCapacity(t *testing.T) {
	const gb = int64(1000 * 1000 * 1000)
	for _, tc := range []struct {
		name string
		a, b int64
		want bool
	}{
		{"equal-480g", 480 * gb, 480 * gb, true},
		{"480g-vs-500g", 480 * gb, 500 * gb, true},
		{"480g-vs-512g", 480 * gb, 512 * gb, true},
		{"exact-10pct", 480 * gb, 528 * gb, true},
		{"over-10pct-1b", 480 * gb, 528*gb + 1, false},
		{"960g-vs-1tb", 960 * gb, 1000 * gb, true},
		{"960g-vs-1024g", 960 * gb, 1024 * gb, true},
		{"480g-vs-960g", 480 * gb, 960 * gb, false},
		{"480g-vs-4tb", 480 * gb, 4000 * gb, false},
		{"reversed-order", 512 * gb, 480 * gb, true},
		{"huge-100tb-no-overflow", 100000 * gb, 105000 * gb, true},
		{"zero", 0, 480 * gb, false},
		{"negative", -1, 480 * gb, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := similarDiskCapacity(tc.a, tc.b); got != tc.want {
				t.Fatalf("similarDiskCapacity(%d, %d) = %v, want %v", tc.a, tc.b, got, tc.want)
			}
		})
	}
}

func TestRecommendedStoragePlanAndDiscover(t *testing.T) {
	const gb = int64(1000 * 1000 * 1000)
	barePair := func(s1, s2 int64, blk1, blk2 string) PXEInventory {
		return PXEInventory{
			Version:  pxeInventoryVersion,
			MAC:      "52:54:00:44:55:77",
			Firmware: "uefi",
			Disks: []PXEDisk{
				{Name: "sda", Serial: "DISK-A", Model: "SSD-A", Size: s1, Location: "internal", Blocked: blk1},
				{Name: "sdb", Serial: "DISK-B", Model: "SSD-B", Size: s2, Location: "internal", Blocked: blk2},
				{Name: "sdc", Serial: "USB-KEEP", Model: "USB", Size: 64 * gb, Location: "external", Blocked: "External disk or unverified internal connection"},
			},
		}
	}
	u22, _ := pxeProfile("ubuntu-22.04")
	u20, _ := pxeProfile("ubuntu-20.04")
	u22Desk, _ := pxeProfile("ubuntu-22.04-desktop")
	u26Desk, _ := pxeProfile("ubuntu-26.04-desktop")
	rocky9, _ := pxeProfile("rocky-9")
	deb12, _ := pxeProfile("debian-12")

	// 1. Healthy Intel IMSM BIOS RAID (with USB) auto-recommends bios-raid-imsm.
	imsm := biosRAIDInventory("uefi")
	for _, p := range []Profile{u22, rocky9, deb12} {
		plan, status := recommendedStoragePlan(imsm, p, pxeLocalSelection)
		if plan == nil || plan.Mode != storageBIOSRAIDIMSM || !strings.Contains(status, "Intel IMSM BIOS RAID") {
			t.Fatalf("%s: expected bios-raid-imsm recommendation, got plan=%+v status=%q", p.ID, plan, status)
		}
	}
	// IMSM with old LVM/swap on the logical volume still recommends bios-raid-imsm.
	imsmOld := biosRAIDInventory("uefi")
	imsmOld.Disks[0].Blocked = "Active swap"
	if plan, _ := recommendedStoragePlan(imsmOld, u22, pxeLocalSelection); plan == nil || plan.Mode != storageBIOSRAIDIMSM {
		t.Fatalf("expected bios-raid-imsm for old-swap IMSM volume, got %+v", plan)
	}
	// IMSM on ubuntu-20.04, Ubuntu Legacy BIOS, or any Desktop must NOT auto-recommend.
	for _, tc := range []struct {
		p   Profile
		inv PXEInventory
	}{
		{u20, imsm},
		{u22, biosRAIDInventory("bios")},
		{u22Desk, imsm},
		{u26Desk, imsm},
	} {
		if plan, _ := recommendedStoragePlan(tc.inv, tc.p, pxeLocalSelection); plan != nil {
			t.Fatalf("%s/%s unexpectedly recommended %+v", tc.p.ID, tc.inv.Firmware, plan)
		}
	}
	// IMSM + extra internal disk, degraded IMSM, or 2 IMSM volumes must NOT auto-recommend.
	imsmExtra := biosRAIDInventory("uefi")
	imsmExtra.Disks = append(imsmExtra.Disks, PXEDisk{Name: "nvme0n1", Serial: "EXTRA-NVME", Size: 480 * gb, Location: "internal"})
	if plan, status := recommendedStoragePlan(imsmExtra, u22, pxeLocalSelection); plan != nil || !strings.Contains(status, "additional internal") {
		t.Fatalf("IMSM with extra internal disk must not auto-recommend: plan=%+v status=%q", plan, status)
	}
	imsmDeg := biosRAIDInventory("uefi")
	imsmDeg.Disks[0].Blocked = "BIOS RAID volume is degraded or inactive"
	if plan, _ := recommendedStoragePlan(imsmDeg, u22, pxeLocalSelection); plan != nil {
		t.Fatalf("degraded IMSM must not auto-recommend: %+v", plan)
	}
	imsmTwo := biosRAIDInventory("uefi")
	vol2 := imsmTwo.Disks[0]
	vol2.Name = "md125"
	vol2.Serial = "imsm:99999999:88888888:77777777:66666666"
	imsmTwo.Disks = append([]PXEDisk{vol2}, imsmTwo.Disks...)
	if plan, _ := recommendedStoragePlan(imsmTwo, u22, pxeLocalSelection); plan != nil {
		t.Fatalf("multi-volume IMSM must not auto-recommend: %+v", plan)
	}

	// 2. No BIOS RAID + exactly 2 matching internal disks (<= 10% capacity diff) -> raid1-lvm.
	for _, pair := range []PXEInventory{
		barePair(480*gb, 480*gb, "", ""),
		barePair(480*gb, 512*gb, "", ""),
		barePair(960*gb, 1000*gb, "Existing LVM/RAID: prepare storage separately", "Active swap"),
	} {
		for _, p := range []Profile{u22, u20, rocky9, deb12} {
			plan, status := recommendedStoragePlan(pair, p, pxeLocalSelection)
			if plan == nil || plan.Mode != storageRAID1LVM || strings.Join(plan.DiskSerials, " ") != "DISK-A DISK-B" {
				t.Fatalf("%s: expected raid1-lvm recommendation, got plan=%+v status=%q", p.ID, plan, status)
			}
		}
	}
	// Non-matching policies or any Desktop profile must never auto-recommend raid1-lvm.
	for _, dp := range []Profile{u22Desk, u26Desk} {
		if plan, _ := recommendedStoragePlan(barePair(480*gb, 480*gb, "", ""), dp, pxeLocalSelection); plan != nil {
			t.Fatalf("%s must not auto-recommend raid1-lvm: %+v", dp.ID, plan)
		}
	}
	for _, pol := range []string{pxeConsole, pxeSingleInternal} {
		if plan, _ := recommendedStoragePlan(barePair(480*gb, 480*gb, "", ""), u22, pol); plan != nil {
			t.Fatalf("policy %s must not auto-recommend raid1-lvm: %+v", pol, plan)
		}
	}

	// 3. Negative cases that MUST NOT auto-recommend software RAID1.
	negatives := []struct {
		name       string
		inv        PXEInventory
		wantStatus string
	}{
		{"size-mismatch-480g-vs-4tb", barePair(480*gb, 4000*gb, "", ""), ">10%"},
		{"size-mismatch-480g-vs-960g", barePair(480*gb, 960*gb, "", ""), ">10%"},
		{"unassembled-isw-raid", barePair(480*gb, 480*gb, "Unsupported storage metadata: isw_raid_member", "Unsupported storage metadata: isw_raid_member"), "Onboard RAID metadata"},
		{"ddf-raid", barePair(480*gb, 480*gb, "Unsupported storage metadata: ddf_raid_member", ""), "Onboard RAID metadata"},
		{"mounted-disk", barePair(480*gb, 480*gb, "Mounted disk", ""), "not eligible"},
		{"small-disk", barePair(100*gb, 100*gb, "", ""), "not eligible"},
		{"three-internal-disks", func() PXEInventory {
			i := barePair(480*gb, 480*gb, "", "")
			i.Disks = append(i.Disks, PXEDisk{Name: "nvme0n1", Serial: "DISK-C", Size: 480 * gb, Location: "internal"})
			return i
		}(), "without a unique smallest OS pair"},
		{"two-480g-plus-512g-ambiguous", func() PXEInventory {
			i := barePair(480*gb, 480*gb, "", "")
			i.Disks = append(i.Disks, PXEDisk{Name: "sdc", Serial: "DISK-C", Size: 512 * gb, Location: "internal"})
			return i
		}(), "without a unique smallest OS pair"},
		{"two-480g-plus-exact-1.5x-720g", func() PXEInventory {
			i := barePair(480*gb, 480*gb, "", "")
			i.Disks = append(i.Disks, PXEDisk{Name: "sdc", Serial: "DISK-C", Size: 720 * gb, Location: "internal"})
			return i
		}(), "without a unique smallest OS pair"},
		{"os-pair-with-mounted-member", func() PXEInventory {
			i := barePair(480*gb, 480*gb, "Mounted disk", "")
			i.Disks = append(i.Disks, PXEDisk{Name: "sdd", Serial: "DATA-1", Size: 4000 * gb, Location: "internal"})
			return i
		}(), "not eligible"},
		{"unknown-location-third-disk", func() PXEInventory {
			i := barePair(480*gb, 480*gb, "", "")
			i.Disks = append(i.Disks, PXEDisk{Name: "sdd", Serial: "ISCSI-D", Size: 480 * gb, Location: "unknown"})
			return i
		}(), "unknown-location"},
		{"duplicate-serial-with-usb", func() PXEInventory {
			i := barePair(480*gb, 480*gb, "", "")
			i.Disks[2].Serial = "DISK-A"
			return i
		}(), "distinct verified serials"},
		{"single-internal-disk", PXEInventory{
			Version: pxeInventoryVersion, MAC: "52:54:00:44:55:77", Firmware: "uefi",
			Disks: []PXEDisk{{Name: "sda", Serial: "DISK-A", Size: 480 * gb, Location: "internal"}},
		}, ""},
	}
	for _, tc := range negatives {
		t.Run(tc.name, func(t *testing.T) {
			plan, status := recommendedStoragePlan(tc.inv, u22, pxeLocalSelection)
			if plan != nil {
				t.Fatalf("%s unexpectedly recommended %+v (status=%q)", tc.name, plan, status)
			}
			if tc.wantStatus != "" && !strings.Contains(status, tc.wantStatus) {
				t.Fatalf("%s status=%q, want substring %q", tc.name, status, tc.wantStatus)
			}
		})
	}

	// 3b. "2 smallest OS SSDs + N larger data disks" (> 1.5x separation) auto-proposes the OS pair
	// while preserving original inventory order and leaving all larger data disks untouched.
	for _, tc := range []struct {
		name      string
		disks     []PXEDisk
		wantPair  string
		wantCount string
	}{
		{
			name: "2x480g-plus-4x4tb",
			disks: []PXEDisk{
				{Name: "sda", Serial: "DATA-1", Size: 4000 * gb, Location: "internal"},
				{Name: "sdb", Serial: "DATA-2", Size: 4000 * gb, Location: "internal"},
				{Name: "nvme0n1", Serial: "OS-1", Size: 480 * gb, Location: "internal"},
				{Name: "nvme1n1", Serial: "OS-2", Size: 500 * gb, Location: "internal"},
				{Name: "sdc", Serial: "DATA-3", Size: 4000 * gb, Location: "internal"},
			},
			wantPair:  "OS-1 OS-2",
			wantCount: "3 larger data disk(s) left untouched",
		},
		{
			name: "2x480g-plus-720g-plus-1byte",
			disks: []PXEDisk{
				{Name: "sda", Serial: "OS-1", Size: 480 * gb, Location: "internal"},
				{Name: "sdb", Serial: "DATA-1", Size: 720*gb + 1, Location: "internal"},
				{Name: "sdc", Serial: "OS-2", Size: 480 * gb, Location: "internal"},
			},
			wantPair:  "OS-1 OS-2",
			wantCount: "1 larger data disk(s) left untouched",
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			inv := PXEInventory{Version: pxeInventoryVersion, MAC: "52:54:00:44:55:77", Firmware: "uefi", Disks: tc.disks}
			plan, status := recommendedStoragePlan(inv, u22, pxeLocalSelection)
			if plan == nil || plan.Mode != storageRAID1LVM || strings.Join(plan.DiskSerials, " ") != tc.wantPair {
				t.Fatalf("%s: got plan=%+v status=%q, want %s", tc.name, plan, status, tc.wantPair)
			}
			if !strings.Contains(status, tc.wantCount) {
				t.Fatalf("%s: status=%q missing %q", tc.name, status, tc.wantCount)
			}
		})
	}

	// 4. End-to-end /discover returns recommended_mode & recommended_disks for both JSON and Debian text formats,
	// while keeping automatic_disk empty (never silent auto-erase).
	s, e := pxeFixture(t, "ubuntu-22.04")
	ticket := pxeTicket(t, s, e, barePair(480*gb, 500*gb, "", ""))
	if ticket["automatic_disk"] != "" || ticket["recommended_mode"] != storageRAID1LVM || ticket["recommended_disks"] != "DISK-A DISK-B" {
		t.Fatalf("unexpected JSON discover recommendation: %+v", ticket)
	}
	ticketIMSM := pxeTicket(t, s, e, imsm)
	if ticketIMSM["automatic_disk"] != "" || ticketIMSM["recommended_mode"] != storageBIOSRAIDIMSM ||
		ticketIMSM["recommended_disks"] != imsm.Disks[0].Serial+" MEMBER-A MEMBER-B" {
		t.Fatalf("unexpected JSON IMSM discover recommendation: %+v", ticketIMSM)
	}
	sd, ed := pxeFixture(t, "debian-12")
	raw, _ := json.Marshal(barePair(480*gb, 500*gb, "", ""))
	req := httptest.NewRequest("POST", "/pxe/"+ed.ID+"/discover", bytes.NewReader(raw))
	req.Header.Set("Authorization", "Bearer "+ed.Token)
	req.Header.Set("Accept", "text/x-ventoy-preseed")
	w := httptest.NewRecorder()
	sd.Handler().ServeHTTP(w, req)
	mustCode(t, w, 200)
	fields := map[string]string{}
	for _, line := range strings.Split(strings.TrimSpace(w.Body.String()), "\n") {
		k, v, _ := strings.Cut(line, "=")
		fields[k] = v
	}
	if fields["automatic_disk"] != "" || fields["recommended_mode"] != storageRAID1LVM || fields["recommended_disks"] != "DISK-A DISK-B" {
		t.Fatalf("unexpected Debian discover recommendation: %+v", fields)
	}
}
