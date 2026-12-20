#!/bin/sh
# Only run by validate_storage_vm.py in a disposable, networkless QEMU guest.
if [ -r /proc/cmdline ]; then
    echo 'Run validate_storage_vm.py; this script is only an initramfs entrypoint.' >&2
    exit 1
fi
export PATH=/qa/bin:/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
mkdir -p /proc /sys /dev /run /tmp /target
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mount -t tmpfs tmpfs /run
exec </dev/console >/dev/console 2>&1
set -eu
finish() { sync; poweroff -f; }
trap 'echo VC_STORAGE_VM_FAILED; finish' EXIT
grep -qw ventoy.storage-test=1 /proc/cmdline
for module in virtio_pci virtio_blk dm_mod raid1 ext4 btrfs; do modprobe "$module"; done
/lib/systemd/systemd-udevd --daemon
udevadm trigger
udevadm settle
# Refuse accidental execution anywhere except the runner's three test disks.
[ "$(cat /sys/block/vda/serial)" = QA-FIRST ]
[ "$(cat /sys/block/vdb/serial)" = QA-SECOND ]
[ "$(cat /sys/block/vdc/serial)" = KEEP ]
[ "$(cat /sys/block/vdc/size)" = 131072 ]
passed=0
check() {
    name=$1 expected=$2 guard=$3 reason=${4:-}
    before=$(sha256sum /dev/vdc)
    status=0
    /bin/sh -eu "/qa/$guard.sh" >/tmp/guard.log 2>&1 || status=$?
    cat /tmp/guard.log
    if [ "$expected" = allow ]; then
        [ "$status" = 0 ]
    else
        [ "$status" != 0 ]
        grep -Fq "$reason" /tmp/guard.log
    fi
    [ "$before" = "$(sha256sum /dev/vdc)" ]
    passed=$((passed + 1))
    echo "PASS $name (unselected disk SHA-256 unchanged)"
}
check empty-whole-disk allow single
for disk in vda vdb; do
    printf 'label: gpt\nsize=32MiB,type=L\nsize=192MiB,type=L\n' | sfdisk "/dev/$disk"
done
printf 'label: gpt\nsize=32MiB,type=L\n' | sfdisk /dev/vdc
udevadm settle
check blank-single allow single
check blank-pair allow raid
mkswap /dev/vda1
mkswap /dev/vdc1
swapon /dev/vda1
swapon /dev/vdc1
mkfs.ext4 -q /dev/vdb1
mount /dev/vdb1 /target
dd if=/dev/zero of=/target/vda1 bs=1048576 count=8
chmod 600 /target/vda1
mkswap /target/vda1
swapon /target/vda1
check partition-swap-preflight allow single
grep -q /dev/vda1 /proc/swaps
check partition-swap-release allow prepare
! grep -q /dev/vda1 /proc/swaps
grep -q /dev/vdc1 /proc/swaps
grep -q /target/vda1 /proc/swaps
swapoff /target/vda1
umount /target
swapoff /dev/vdc1
pvcreate -y /dev/vda1 /dev/vdb1 /dev/vdc1
check orphan-pv allow single
vgcreate oldvg /dev/vda1
lvcreate -L 8M -n root oldvg
mkfs.ext4 -q /dev/oldvg/root
check active-lvm allow single
mount /dev/oldvg/root /target
check mounted-lv deny single 'Selected storage is mounted'
umount /target
mkswap /dev/oldvg/root
swapon /dev/oldvg/root
check active-swap-preflight allow single
grep -q /dev/dm-0 /proc/swaps
check active-swap-release allow prepare
! grep -q /dev/dm-0 /proc/swaps
vgchange -an oldvg
check inactive-lvm allow single
# Restrict VG creation to the independent keep disk, just as when another
# installed system is attached later. Both groups really are named oldvg.
vgcreate --config 'devices { filter = [ "a|^/dev/vdc1$|", "r|.*|" ] }' oldvg /dev/vdc1
pvs -o pv_name,vg_name,vg_uuid
if [ -f /qa/baseline.sh ]; then
    check baseline-duplicate-name deny baseline 'Existing storage spans an unselected disk'
fi
check independent-same-name-single allow single
check independent-same-name-pair allow raid
check repeated-preflight allow single
check authorized-duplicate-name-preparation allow prepare
check repeated-preparation allow prepare
selected_uuid=$(pvs --noheadings -o vg_uuid /dev/vda1 | tr -d ' ')
keep_uuid=$(pvs --noheadings -o vg_uuid /dev/vdc1 | tr -d ' ')
vgrename "$selected_uuid" vcvg
vgrename --config 'devices { filter = [ "a|^/dev/vdc1$|", "r|.*|" ] }' "$keep_uuid" vcvg
check same-destination-single allow single
check same-destination-pair deny raid 'destination volume group name belongs to unselected storage'
# Remove only the disposable keep VG after proving that the guard preserved it.
vgremove -y --select "vg_uuid=$keep_uuid"
pvremove /dev/vdc1
vgrename "$selected_uuid" oldvg
vgextend oldvg /dev/vdb1
check spanning-selected-pair allow raid
check spanning-single deny single 'Existing storage spans an unselected disk'
vgextend oldvg /dev/vdc1
check spanning-third deny raid 'Existing storage spans an unselected disk'
vgremove -y oldvg
pvremove /dev/vda1 /dev/vdb1 /dev/vdc1
mdadm --create /dev/md0 --run --level=1 --raid-devices=2 --assume-clean /dev/vda1 /dev/vdb1
udevadm settle
check active-md-pair allow raid
check active-md-single deny single 'Existing storage spans an unselected disk'
mkswap /dev/md0
swapon /dev/md0
check md-swap-single deny prepare 'Existing storage spans an unselected disk'
grep -q /dev/md0 /proc/swaps
check md-swap-release allow raid-prepare
! grep -q /dev/md0 /proc/swaps
mdadm --stop /dev/md0
check inactive-md-pair allow raid
check inactive-md-single deny single 'Existing storage spans an unselected disk'
# The remaining superblock still describes two healthy slots. Remove only
# the other fixture's kernel partition mapping and confirm the actual census.
partx -d --nr 1 /dev/vdb
udevadm settle
[ ! -b /dev/vdb1 ]
check inactive-md-missing deny single 'RAID array has a missing member'
# Keep the missing partition offline for the rest of this disposable guest.
# Re-adding it can let udev assemble the old array before fixture cleanup.
# Later MD fixtures use vdc1, and Btrfs uses the independent vdb2 partition.
mdadm --zero-superblock /dev/vda1
mdadm --create /dev/md0 --run --level=1 --raid-devices=2 --assume-clean /dev/vda1 /dev/vdc1
udevadm settle
check md-third deny raid 'Existing storage spans an unselected disk'
mdadm --stop /dev/md0
mdadm --zero-superblock /dev/vda1 /dev/vdc1
mdadm --create /dev/md0 --run --level=1 --raid-devices=2 --assume-clean /dev/vda1 missing
udevadm settle
[ "$(cat /sys/block/md0/md/degraded)" = 1 ]
check active-md-degraded deny single 'RAID'
mdadm --stop /dev/md0
check inactive-md-degraded deny single 'RAID'
mdadm --zero-superblock /dev/vda1
mkfs.btrfs -q -f /dev/vda2
check single-device-btrfs allow single
mount -t btrfs /dev/vda2 /target
check mounted-btrfs deny single 'Unsupported storage metadata'
umount /target
mkfs.btrfs -q -f -d raid1 -m raid1 /dev/vda2 /dev/vdb2
keep_member=$(sha256sum /dev/vdb2)
check unmounted-btrfs-across-disks deny single 'Unsupported storage metadata'
check unmounted-btrfs-pair deny raid 'Unsupported storage metadata'
[ "$keep_member" = "$(sha256sum /dev/vdb2)" ]
partx -d --nr 2 /dev/vdb
udevadm settle
[ ! -b /dev/vdb2 ]
check unmounted-btrfs-missing-member deny single 'Unsupported storage metadata'
# Exercise the rendered Intel IMSM BIOS RAID guard against a real kernel IMSM container + RAID1 volume.
[ -f /qa/bios-raid.sh ]
[ -x /qa/bin/mdmon ]
if [ ! -e /sbin/mdmon ]; then mkdir -p /sbin; ln -s /qa/bin/mdmon /sbin/mdmon; fi
partx -d /dev/vda 2>/dev/null || true
partx -d /dev/vdb 2>/dev/null || true
udevadm settle
mdadm --zero-superblock /dev/vda1 /dev/vda2 /dev/vdb1 /dev/vdb2 2>/dev/null || true
dd if=/dev/zero of=/dev/vda bs=1048576 count=4
dd if=/dev/zero of=/dev/vdb bs=1048576 count=4
dd if=/dev/zero of=/dev/vda bs=1048576 seek=$((131072 - 4)) count=4
dd if=/dev/zero of=/dev/vdb bs=1048576 seek=$((131072 - 4)) count=4
partx -u /dev/vda /dev/vdb 2>/dev/null || true
udevadm settle
mkdir -p /dev/md /run/mdadm
IMSM_NO_PLATFORM=1 mdadm --create /dev/md/imsm0 -e imsm -n 2 /dev/vda /dev/vdb --run
IMSM_NO_PLATFORM=1 mdadm --create /dev/md/Volume0 -l 1 -n 2 /dev/md/imsm0 --assume-clean --run
udevadm settle
imsm_vol=$(readlink -f /dev/md/Volume0)
imsm_uuid=$(LC_ALL=C mdadm --detail --export "$imsm_vol" | sed -n 's/^MD_UUID=//p' | tr A-F a-f)
[ -n "$imsm_uuid" ]
sed "s/^vc_expected_vol=.*/vc_expected_vol='imsm:$imsm_uuid'/" /qa/bios-raid.sh > /qa/bios-raid-match.sh
printf '%s\nvc_storage_prepare\n' "$(cat /qa/bios-raid-match.sh)" > /qa/bios-raid-prepare.sh
# Unmodified fixture carries a synthetic UUID and must fail closed.
check imsm-uuid-mismatch deny bios-raid 'missing or ambiguous'
# Matching live kernel IMSM container + RAID1 volume must pass both preflight and post-claim prepare.
check imsm-healthy-preflight allow bios-raid-match
check imsm-healthy-prepare allow bios-raid-prepare
# Mounted IMSM volume must be rejected.
mkfs.ext4 -q "$imsm_vol"
mount "$imsm_vol" /target
check imsm-mounted-deny deny bios-raid-match 'Selected BIOS RAID volume is mounted'
umount /target
udevadm settle
mdadm --stop "$imsm_vol"
mdadm --stop /dev/md/imsm0
echo "VC_STORAGE_VM_PASS $passed"
trap - EXIT
finish
