package center

import (
	"encoding/json"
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
