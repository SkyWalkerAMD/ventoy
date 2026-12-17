#!/bin/bash
# Bound to the authorized Intel IMSM BIOS RAID volume identity and its member
# physical disk serials. Verifies installation placement, ensures mdadm.conf +
# initramfs carry IMSM assembly, and ensures UEFI fallback boot files exist.
set -euo pipefail
umask 077
mode=${1:---check}
case "$mode" in --apply|--check) ;; *) exit 2;; esac
fail() { echo "Ventoy BIOS RAID: $*" >&2; exit 1; }
serial_of() {
    local value
    value=$(udevadm info --query=property --path="/sys/class/block/$1" | sed -n 's/^ID_SERIAL_SHORT=//p')
    for file in "/sys/class/block/$1/device/serial" "/sys/class/block/$1/serial"; do
        if [ -z "$value" ] && [ -r "$file" ]; then value=$(cat "$file"); fi
    done
    if [ -z "$value" ]; then value=$(lsblk -dn -o SERIAL "/dev/$1"); fi
    printf '%s\n' "$value" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
}
expected_vol={{sh (index .Request.StoragePlan.DiskSerials 0)}}
expected_disks=()
{{range $i, $s := .Request.StoragePlan.DiskSerials}}{{if $i}}found=()
for device in /sys/block/*; do
    name=${device##*/}
    case "$name" in sd*|hd*|vd*|xvd*|nvme*n*) ;; *) continue;; esac
    if [ "$(serial_of "$name")" = {{sh $s}} ]; then found+=("$name"); fi
done
[ "${#found[@]}" = 1 ] || fail 'Installed BIOS RAID member is missing or ambiguous'
expected_disks+=("${found[0]}")
{{end}}{{end}}
[ "${#expected_disks[@]}" -ge 2 ] || fail 'Invalid BIOS RAID member count'
expected_sorted=$(printf '%s\n' "${expected_disks[@]}" | LC_ALL=C sort -u)
[ "$(printf '%s\n' "$expected_sorted" | wc -l)" = "${#expected_disks[@]}" ] || fail 'Duplicate resolved BIOS RAID members'

partition_parent_md() {
    local src real name parent
    src=$(findmnt -n -o SOURCE "$1") || fail "Mount $1 is missing"
    real=$(readlink -f "${src%%\[*}") || fail "Cannot resolve $1 source"
    case "$real" in /dev/*) ;; *) fail "Unexpected $1 source: $real";; esac
    name=${real##*/}
    [ -f "/sys/class/block/$name/partition" ] || fail "$1 is not on a BIOS RAID partition"
    parent=$(readlink -f "/sys/class/block/$name"); parent=${parent%/*}; parent=${parent##*/}
    case "$parent" in md[0-9]*) ;; *) fail "$1 is not on an MD BIOS RAID volume: $parent";; esac
    printf '%s\n' "$parent"
}

root_md=$(partition_parent_md /)
boot_md=$(partition_parent_md /boot)
[ "$root_md" = "$boot_md" ] || fail 'Root and /boot must reside on the same BIOS RAID volume'
{{if eq .Machine.Firmware "uefi"}}efi_md=$(partition_parent_md /boot/efi)
[ "$efi_md" = "$root_md" ] || fail '/boot/efi must reside on the same BIOS RAID volume'
{{end}}
[ -r "/sys/class/block/$root_md/md/metadata_version" ] || fail 'Missing MD metadata version'
meta=$(cat "/sys/class/block/$root_md/md/metadata_version")
case "$meta" in external:*) ;; *) fail "Target MD array is not external IMSM metadata: $meta";; esac
cont=${meta#external:}; cont=${cont#/}; cont=${cont#-}; cont=${cont%%/*}
case "$cont" in md[0-9]*) ;; *) fail "Invalid IMSM container name: $cont";; esac
[ -r "/sys/class/block/$cont/md/metadata_version" ] && [ "$(cat "/sys/class/block/$cont/md/metadata_version")" = external:imsm ] || fail 'Target MD container is not Intel IMSM'
md_level=$(cat "/sys/class/block/$root_md/md/level" 2>/dev/null || true)
case "$md_level" in raid0|raid1|raid5|raid10) ;; *) fail "Unsupported BIOS RAID level: $md_level";; esac
if [ -r "/sys/class/block/$root_md/md/degraded" ]; then
    [ "$(cat "/sys/class/block/$root_md/md/degraded")" = 0 ] || fail 'BIOS RAID volume is degraded'
elif [ "$md_level" != raid0 ]; then
    fail 'BIOS RAID degraded status is unreadable'
fi
actual_uuid=$(LC_ALL=C mdadm --detail --export "/dev/$root_md" | sed -n 's/^MD_UUID=//p' | tr A-F a-f)
[ "imsm:$actual_uuid" = "$expected_vol" ] || fail 'Installed BIOS RAID volume UUID mismatch'

actual_disks=()
for slave in "/sys/class/block/$root_md"/slaves/*; do
    [ -e "$slave" ] || continue
    real=$(readlink -f "$slave") || fail 'Cannot resolve BIOS RAID slave'
    [ ! -f "$real/partition" ] || fail 'BIOS RAID slave must be a whole physical disk'
    actual_disks+=("${real##*/}")
done
actual_sorted=$(printf '%s\n' "${actual_disks[@]}" | LC_ALL=C sort -u)
[ "$actual_sorted" = "$expected_sorted" ] || fail 'Installed BIOS RAID member set does not match authorization'

{{if eq .Machine.Firmware "uefi"}}[ -d /boot/efi/EFI ] || fail 'Native EFI installation is missing'
if [ "$mode" = --apply ]; then
    vendor=
    for dir in /boot/efi/EFI/*; do
        [ -d "$dir" ] || continue
        case "${dir##*/}" in BOOT|boot) continue;; esac
        if [ -f "$dir/shimx64.efi" ] && [ -f "$dir/grubx64.efi" ]; then
            [ -z "$vendor" ] || fail 'More than one EFI vendor installation'
            vendor=$dir
        fi
    done
    [ -n "$vendor" ] || fail 'Signed shim/GRUB pair is missing'
    mkdir -p /boot/efi/EFI/BOOT
    if [ ! -s /boot/efi/EFI/BOOT/BOOTX64.EFI ]; then
        cp "$vendor/shimx64.efi" /boot/efi/EFI/BOOT/BOOTX64.EFI
    fi
    if [ ! -s /boot/efi/EFI/BOOT/grubx64.efi ]; then
        cp "$vendor/grubx64.efi" /boot/efi/EFI/BOOT/grubx64.efi
    fi
    for extra in mmx64.efi grub.cfg; do
        if [ -f "$vendor/$extra" ] && [ ! -s "/boot/efi/EFI/BOOT/$extra" ]; then
            cp "$vendor/$extra" "/boot/efi/EFI/BOOT/$extra"
        fi
    done
fi
test -s /boot/efi/EFI/BOOT/BOOTX64.EFI
test -s /boot/efi/EFI/BOOT/grubx64.efi
{{else}}if [ "$mode" = --apply ]; then
    grub=grub-install
    if command -v grub2-install >/dev/null 2>&1; then
        grub=grub2-install
    fi
    "$grub" --target=i386-pc "/dev/$root_md"
fi
test -s /boot/grub/grub.cfg || test -s /boot/grub2/grub.cfg || fail 'Legacy BIOS GRUB configuration is missing'
{{end}}
if [ "$mode" = --apply ]; then
    scan=$(LC_ALL=C mdadm --detail --scan)
    [ -n "$scan" ] || fail 'mdadm --detail --scan returned no IMSM entries'
    if [ -d /etc/mdadm ]; then
        conf=/etc/mdadm/mdadm.conf
    else
        conf=/etc/mdadm.conf
    fi
    work=$(mktemp -d /run/ventoy-bios-raid.XXXXXX)
    trap 'rm -rf -- "$work"' EXIT
    if [ -f "$conf" ]; then
        grep -Ev '^[[:space:]]*ARRAY[[:space:]]' "$conf" > "$work/mdadm.conf" || true
    else
        : > "$work/mdadm.conf"
    fi
    printf '%s\n' "$scan" >> "$work/mdadm.conf"
    install -m 0644 "$work/mdadm.conf" "$conf"
    if [ -d /etc/initramfs-tools ]; then
        update-initramfs -u -k all
    elif command -v dracut >/dev/null; then
        dracut --regenerate-all --force
    fi
    mkdir -p /var/lib/ventoy-center
    printf '%s\n' {{range .Request.StoragePlan.DiskSerials}}{{sh .}} {{end}}> /var/lib/ventoy-center/bios-raid-target-serials.next
    mv -f /var/lib/ventoy-center/bios-raid-target-serials.next /var/lib/ventoy-center/bios-raid-target-serials
fi
echo "Ventoy BIOS RAID: /dev/$root_md ($expected_vol) and member set verified"
