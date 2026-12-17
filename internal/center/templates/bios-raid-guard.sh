# Read-only storage verification for an explicitly authorized Intel IMSM BIOS
# RAID logical volume. Preserves the IMSM container and array metadata while
# confining partitioning and any swap/LVM cleanup strictly to the verified volume.
{{template "storage-probe.sh" .}}
vc_storage_verify() {
vc_scope=$(mktemp -d /tmp/ventoy-biosraid.XXXXXX)
vc_selected=$vc_scope/selected
vc_expected_members=$vc_scope/expected-members
vc_actual_members=$vc_scope/actual-members
vc_nodes=$vc_scope/nodes
: > "$vc_selected"
: > "$vc_expected_members"
: > "$vc_actual_members"
: > "$vc_nodes"
vc_storage_fail() { echo "Ventoy storage: $*" >&2; exit 1; }
vc_blkid_bin=$(vc_blkid_path) || vc_storage_fail 'Installer lacks util-linux blkid for storage verification'
command -v sort >/dev/null || vc_storage_fail 'Installer storage comparison tool is missing'
command -v mdadm >/dev/null || vc_storage_fail 'Installer RAID inspection tool is missing'
vc_serial() (
    vc_props=$(udevadm info --query=property --path="/sys/class/block/$1") || exit 1
    vc_value=$(printf '%s\n' "$vc_props" | sed -n 's/^ID_SERIAL_SHORT=//p')
    for vc_file in "/sys/class/block/$1/device/serial" "/sys/class/block/$1/serial"; do
        if [ -z "$vc_value" ] && [ -r "$vc_file" ]; then vc_value=$(cat "$vc_file"); fi
    done
    if [ -z "$vc_value" ] && command -v lsblk >/dev/null; then vc_value=$(lsblk -dn -o SERIAL "/dev/$1"); fi
    printf '%s\n' "$vc_value" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
)
vc_resolve() (
    vc_count=0; vc_match=
    for vc_path in /sys/block/*; do
        vc_name=${vc_path##*/}
        case "$vc_name" in sd*|hd*|vd*|xvd*|nvme*n*) ;; *) continue;; esac
        if [ "$(vc_serial "$vc_name")" = "$1" ]; then vc_count=$((vc_count + 1)); vc_match=$vc_name; fi
    done
    [ "$vc_count" = 1 ] || exit 1
    printf '%s\n' "$vc_match"
)
vc_expected_vol={{sh (index .Request.StoragePlan.DiskSerials 0)}}
{{range $i, $s := .Request.StoragePlan.DiskSerials}}{{if $i}}vc_member=$(vc_resolve {{sh $s}}) || vc_storage_fail 'BIOS RAID member serial is missing or ambiguous'
case "$vc_member" in ''|*[!a-zA-Z0-9_-]*) vc_storage_fail 'Invalid BIOS RAID member name';; esac
[ -b "/dev/$vc_member" ] || vc_storage_fail 'BIOS RAID member is not a block device'
[ "$(cat "/sys/block/$vc_member/ro")" = 0 ] && [ "$(cat "/sys/block/$vc_member/removable")" = 0 ] || vc_storage_fail 'Read-only or removable BIOS RAID member'
vc_properties=$(udevadm info --query=property --path="/sys/block/$vc_member") || vc_storage_fail 'Cannot inspect BIOS RAID member connection'
vc_transport=
{{if ne $.Target.Installer "preseed"}}vc_transport=$(lsblk -dn -o TRAN "/dev/$vc_member") || vc_storage_fail 'Cannot inspect BIOS RAID member transport'
{{end}}[ "$(vc_disk_location "/sys/block/$vc_member" "$vc_properties" "$vc_transport")" = internal ] || vc_storage_fail 'External or unverified BIOS RAID member connection'
for vc_mnode in "/sys/block/$vc_member" "/sys/block/$vc_member"/"$vc_member"*; do
    [ "$vc_mnode" = "/sys/block/$vc_member" ] || [ -f "$vc_mnode/partition" ] || continue
    [ -r "$vc_mnode/dev" ] || vc_storage_fail 'Cannot inspect BIOS RAID physical member device'
    vc_member_devno=$(cat "$vc_mnode/dev")
    while read -r vc_mid vc_parent vc_mdev vc_rest; do
        [ "$vc_mdev" != "$vc_member_devno" ] || vc_storage_fail 'BIOS RAID physical member is mounted; stopped'
    done < /proc/self/mountinfo
    vc_mdev_path="/dev/${vc_mnode##*/}"
    while read -r vc_mswap vc_rest; do
        if [ "$vc_mswap" = Filename ]; then continue; fi
        vc_mswap=$(readlink -f "$vc_mswap") || vc_storage_fail 'Cannot inspect active swap on BIOS RAID member'
        [ "$vc_mswap" != "$vc_mdev_path" ] || vc_storage_fail 'Active swap on BIOS RAID physical member; stopped'
    done < /proc/swaps
done
printf '%s\n' "$vc_member" >> "$vc_expected_members"
{{end}}{{end}}
LC_ALL=C sort -u "$vc_expected_members" > "$vc_scope/expected-members.sorted" || vc_storage_fail 'Cannot sort BIOS RAID members'
[ "$(wc -l < "$vc_scope/expected-members.sorted")" = "$(wc -l < "$vc_expected_members")" ] || vc_storage_fail 'BIOS RAID member serials resolve to duplicate disks'
mv "$vc_scope/expected-members.sorted" "$vc_expected_members"

vc_md_count=0
vc_md_name=
vc_md_container=
vc_md_export_container=
for vc_md_path in /sys/block/md*; do
    [ -d "$vc_md_path/md" ] && [ -r "$vc_md_path/size" ] && [ -r "$vc_md_path/md/metadata_version" ] || continue
    vc_cand=${vc_md_path##*/}
    case "$vc_cand" in md[0-9]*) ;; *) continue;; esac
    vc_sectors=$(cat "$vc_md_path/size")
    case "$vc_sectors" in ''|0|*[!0-9]*) continue;; esac
    vc_meta=$(cat "$vc_md_path/md/metadata_version")
    case "$vc_meta" in external:*) ;; *) continue;; esac
    vc_rest=${vc_meta#external:}
    vc_rest=${vc_rest#/}
    vc_rest=${vc_rest#-}
    vc_cont=${vc_rest%%/*}
    case "$vc_cont" in md[0-9]*) ;; *) continue;; esac
    [ "$vc_cont" != "$vc_cand" ] && [ -r "/sys/block/$vc_cont/md/metadata_version" ] || continue
    [ "$(cat "/sys/block/$vc_cont/md/metadata_version")" = external:imsm ] || continue
    LC_ALL=C mdadm --detail --export "/dev/$vc_cand" > "$vc_scope/md-export" 2>/dev/null || continue
    vc_uuid=$(sed -n 's/^MD_UUID=//p' "$vc_scope/md-export" | tr A-F a-f)
    if [ "imsm:$vc_uuid" = "$vc_expected_vol" ]; then
        vc_md_count=$((vc_md_count + 1))
        vc_md_name=$vc_cand
        vc_md_container=$vc_cont
        vc_md_export_container=$(sed -n 's/^MD_CONTAINER=//p' "$vc_scope/md-export")
    fi
done
[ "$vc_md_count" = 1 ] && [ -n "$vc_md_name" ] || vc_storage_fail 'Authorized BIOS IMSM RAID volume is missing or ambiguous'
case "$vc_md_name" in ''|*[!a-zA-Z0-9_-]*) vc_storage_fail 'Invalid BIOS RAID volume name';; esac
[ -b "/dev/$vc_md_name" ] || vc_storage_fail 'BIOS RAID volume is not a block device'
[ "$(cat "/sys/block/$vc_md_name/ro")" = 0 ] || vc_storage_fail 'BIOS RAID volume is read-only'
[ "$(cat "/sys/block/$vc_md_name/size")" -ge 234375000 ] || vc_storage_fail 'BIOS RAID volume is smaller than 120 GB'
[ -n "$vc_md_export_container" ] && [ "$(readlink -f "$vc_md_export_container")" = "$(readlink -f "/dev/$vc_md_container")" ] || vc_storage_fail 'BIOS RAID container identity mismatch'
LC_ALL=C mdadm --detail --export "/dev/$vc_md_container" > "$vc_scope/cont-export" || vc_storage_fail 'Cannot inspect BIOS RAID container'
[ "$(sed -n 's/^MD_METADATA=//p' "$vc_scope/cont-export")" = imsm ] || vc_storage_fail 'BIOS RAID container is not Intel IMSM'
vc_md_level=$(cat "/sys/block/$vc_md_name/md/level" 2>/dev/null || true)
case "$vc_md_level" in raid0|raid1|raid5|raid10) ;; *) vc_storage_fail "Unsupported BIOS RAID level: $vc_md_level";; esac
if [ -r "/sys/block/$vc_md_name/md/degraded" ]; then
    [ "$(cat "/sys/block/$vc_md_name/md/degraded")" = 0 ] || vc_storage_fail 'BIOS RAID volume is degraded'
elif [ "$vc_md_level" != raid0 ]; then
    vc_storage_fail 'BIOS RAID volume degraded status is unreadable'
fi
vc_md_state=$(cat "/sys/block/$vc_md_name/md/array_state" 2>/dev/null || true)
case "$vc_md_state" in clean|active|active-idle|read-auto|write-pending) ;; *) vc_storage_fail "BIOS RAID volume is not healthy: $vc_md_state";; esac

for vc_slave in "/sys/block/$vc_md_name"/slaves/*; do
    [ -e "$vc_slave" ] || vc_storage_fail 'BIOS RAID volume has no member disks'
    vc_slave_real=$(readlink -f "$vc_slave") || vc_storage_fail 'Cannot resolve BIOS RAID member'
    [ ! -f "$vc_slave_real/partition" ] || vc_storage_fail 'BIOS RAID member must be a whole physical disk'
    vc_slave_name=${vc_slave_real##*/}
    case "$vc_slave_name" in sd*|hd*|vd*|xvd*|nvme*n*) ;; *) vc_storage_fail "Unexpected BIOS RAID member: $vc_slave_name";; esac
    printf '%s\n' "$vc_slave_name" >> "$vc_actual_members"
done
LC_ALL=C sort -u "$vc_actual_members" > "$vc_scope/actual-members.sorted" || vc_storage_fail 'Cannot sort actual BIOS RAID members'
mv "$vc_scope/actual-members.sorted" "$vc_actual_members"
cmp -s "$vc_expected_members" "$vc_actual_members" || vc_storage_fail 'BIOS RAID physical members do not match authorization'
: > "$vc_scope/container-members"
for vc_cslave in "/sys/block/$vc_md_container"/slaves/*; do
    [ -e "$vc_cslave" ] || vc_storage_fail 'BIOS RAID container has no member disks'
    vc_cslave_real=$(readlink -f "$vc_cslave") || vc_storage_fail 'Cannot resolve BIOS RAID container member'
    [ ! -f "$vc_cslave_real/partition" ] || vc_storage_fail 'BIOS RAID container member must be a whole disk'
    printf '%s\n' "${vc_cslave_real##*/}" >> "$vc_scope/container-members"
done
LC_ALL=C sort -u "$vc_scope/container-members" > "$vc_scope/container-members.sorted" || vc_storage_fail 'Cannot sort BIOS RAID container members'
cmp -s "$vc_actual_members" "$vc_scope/container-members.sorted" || vc_storage_fail 'Multi-volume or spare-bearing BIOS RAID container is not supported'
for vc_other_md in /sys/block/md*; do
    [ -d "$vc_other_md/md" ] && [ -r "$vc_other_md/md/metadata_version" ] || continue
    vc_other_name=${vc_other_md##*/}
    [ "$vc_other_name" != "$vc_md_name" ] && [ "$vc_other_name" != "$vc_md_container" ] || continue
    vc_other_meta=$(cat "$vc_other_md/md/metadata_version" 2>/dev/null || true)
    case "$vc_other_meta" in external:*) ;; *) continue;; esac
    vc_other_rest=${vc_other_meta#external:}; vc_other_rest=${vc_other_rest#/}; vc_other_rest=${vc_other_rest#-}
    if [ "${vc_other_rest%%/*}" = "$vc_md_container" ]; then
        vc_storage_fail 'Multi-volume BIOS RAID container is not supported'
    fi
done
printf '%s\n' "$vc_md_name" > "$vc_selected"

# Walk ONLY upward from the verified IMSM logical volume (its partitions and
# upper DM/LVM holders) so sibling volumes in the same container stay untouched.
vc_walk_up() (
    vc_node=$1
    case "$vc_node" in ''|*[!a-zA-Z0-9_-]*) exit 1;; esac
    [ -r "/sys/class/block/$vc_node/dev" ] || exit 1
    if grep -qx "$vc_node" "$vc_nodes"; then exit 0; fi
    printf '%s\n' "$vc_node" >> "$vc_nodes"
    for vc_link in "/sys/class/block/$vc_node"/holders/*; do
        [ ! -e "$vc_link" ] || vc_walk_up "${vc_link##*/}" || exit 1
    done
    if [ ! -r "/sys/class/block/$vc_node/partition" ]; then
        for vc_partition in "/sys/class/block/$vc_node"/"$vc_node"*; do
            [ ! -r "$vc_partition/partition" ] || vc_walk_up "${vc_partition##*/}" || exit 1
        done
    fi
)
vc_walk_up "$vc_md_name" || vc_storage_fail 'Cannot inspect BIOS RAID volume partitions or holders'

command -v pvs >/dev/null || vc_storage_fail 'Installer LVM inspection tool is missing'
pvs --noheadings --separator '|' -o pv_name,vg_name,vg_uuid > "$vc_scope/pvs" || vc_storage_fail 'Cannot inspect existing volume groups'
: > "$vc_scope/vgs"
: > "$vc_scope/known-pvs"
: > "$vc_scope/vg-identities"
while IFS='|' read -r vc_pv vc_vg vc_vg_uuid; do
    vc_pv=$(printf '%s' "$vc_pv" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    vc_vg=$(printf '%s' "$vc_vg" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    vc_vg_uuid=$(printf '%s' "$vc_vg_uuid" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    if [ -n "$vc_vg" ]; then printf '%s|%s\n' "$vc_vg_uuid" "$vc_vg" >> "$vc_scope/vg-identities"; fi
    vc_dev=$(readlink -f "$vc_pv") || continue
    printf '%s\n' "$vc_dev" >> "$vc_scope/known-pvs"
    [ -n "$vc_vg" ] || continue
    if grep -qx "${vc_dev##*/}" "$vc_nodes"; then
        [ -n "$vc_vg_uuid" ] || vc_storage_fail 'The old volume group identity is missing'
        printf '%s\n' "$vc_vg_uuid" >> "$vc_scope/vgs"
    fi
done < "$vc_scope/pvs"

while read -r vc_node; do
    vc_signature=$(vc_storage_signature "/dev/$vc_node") || vc_storage_fail "Cannot verify storage signatures on /dev/$vc_node"
    case "$vc_signature" in
        isw_raid_member|ddf_raid_member|zfs_member|bcache|btrfs|mpath_member|linux_raid_member)
            vc_storage_fail "Unsupported storage metadata on /dev/$vc_node: $vc_signature";;
    esac
    if [ "$vc_signature" = LVM2_member ]; then
        grep -Fxq "/dev/$vc_node" "$vc_scope/known-pvs" || vc_storage_fail 'An existing LVM member could not be fully inspected'
    fi
done < "$vc_nodes"

while IFS='|' read -r vc_pv vc_vg vc_vg_uuid; do
    vc_pv=$(printf '%s' "$vc_pv" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    vc_vg=$(printf '%s' "$vc_vg" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    vc_vg_uuid=$(printf '%s' "$vc_vg_uuid" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    [ -n "$vc_vg_uuid" ] && grep -Fxq "$vc_vg_uuid" "$vc_scope/vgs" || continue
    [ -b "$vc_pv" ] || vc_storage_fail 'The old volume group has a missing member'
    vc_dev=$(readlink -f "$vc_pv") || vc_storage_fail 'Cannot resolve old volume group member'
    grep -qx "${vc_dev##*/}" "$vc_nodes" || vc_storage_fail "Existing LVM spans outside the selected BIOS RAID volume: $vc_pv"
done < "$vc_scope/pvs"

: > "$vc_scope/swaps"
: > "$vc_scope/devices"
while read -r vc_node; do
    vc_devno=$(cat "/sys/class/block/$vc_node/dev")
    printf '%s|%s\n' "$vc_node" "$vc_devno" >> "$vc_scope/devices"
    while read -r vc_mid vc_parent vc_mdev vc_rest; do
        [ "$vc_mdev" != "$vc_devno" ] || vc_storage_fail 'Selected BIOS RAID volume is mounted; stopped'
    done < /proc/self/mountinfo
    while read -r vc_swap vc_rest; do
        if [ "$vc_swap" = Filename ]; then continue; fi
        vc_swap=$(readlink -f "$vc_swap") || vc_storage_fail 'Cannot resolve active swap'
        if [ "$vc_swap" = "/dev/$vc_node" ]; then
            [ -b "$vc_swap" ] || vc_storage_fail 'Selected swap is not a block device'
            command -v swapoff >/dev/null || vc_storage_fail 'Installer swap release tool is missing'
            printf '%s\n' "$vc_swap" >> "$vc_scope/swaps"
        fi
    done < /proc/swaps
done < "$vc_nodes"

: > "$vc_scope/renames"
while IFS='|' read -r vc_vg_uuid vc_vg; do
    grep -Fxq "$vc_vg_uuid" "$vc_scope/vgs" || continue
    case "$vc_vg_uuid" in ''|*[!a-zA-Z0-9-]*) vc_storage_fail 'Invalid old volume group identity';; esac
    vc_new_name=vc_rebuild_$(printf '%s' "$vc_vg_uuid" | tr -d '-')
    vc_duplicate=no
    vc_name_used=no
    while IFS='|' read -r vc_other_uuid vc_other_name; do
        if [ "$vc_other_name" = "$vc_vg" ] && [ "$vc_other_uuid" != "$vc_vg_uuid" ]; then vc_duplicate=yes; fi
        if [ "$vc_other_name" = "$vc_new_name" ] && [ "$vc_other_uuid" != "$vc_vg_uuid" ]; then vc_name_used=yes; fi
    done < "$vc_scope/vg-identities"
    if [ "$vc_duplicate" = yes ]; then
        [ "$vc_name_used" = no ] || vc_storage_fail 'Temporary rebuild volume group name is already in use'
        command -v vgrename >/dev/null || vc_storage_fail 'Installer LVM rename tool is missing'
        vc_rename="$vc_vg_uuid|$vc_new_name"
        grep -Fxq "$vc_rename" "$vc_scope/renames" || printf '%s\n' "$vc_rename" >> "$vc_scope/renames"
    fi
done < "$vc_scope/vg-identities"
}
vc_storage_verify
vc_storage_prepare() {
    vc_previous_scope=$vc_scope
    vc_storage_verify
    for vc_snapshot in pvs devices selected actual-members; do
        vc_before=$(LC_ALL=C sort "$vc_previous_scope/$vc_snapshot") || vc_storage_fail 'Cannot compare storage'
        vc_after=$(LC_ALL=C sort "$vc_scope/$vc_snapshot") || vc_storage_fail 'Cannot compare storage'
        [ "$vc_before" = "$vc_after" ] || vc_storage_fail 'Storage changed after verification; boot PXE again'
    done
    while read -r vc_swap; do
        echo "Ventoy storage: releasing selected old swap: $vc_swap"
        swapoff "$vc_swap" || vc_storage_fail 'Cannot release selected old swap; free installer RAM and retry'
    done < "$vc_scope/swaps"
    while read -r vc_swap vc_rest; do
        if [ "$vc_swap" = Filename ]; then continue; fi
        vc_swap=$(readlink -f "$vc_swap") || vc_storage_fail 'Cannot recheck active swap'
        if [ "$vc_swap" != "${vc_swap#/dev/}" ] && grep -Fxq "${vc_swap#/dev/}" "$vc_nodes"; then
            vc_storage_fail 'Selected swap remains active; stopped'
        fi
    done < /proc/swaps
    while IFS='|' read -r vc_vg_uuid vc_new_name; do
        vgrename "$vc_vg_uuid" "$vc_new_name" || vc_storage_fail 'Cannot disambiguate the selected old volume group'
    done < "$vc_scope/renames"
    udevadm settle || vc_storage_fail 'Cannot settle renamed volume groups'
}
disk=$vc_md_name
vc_imsm_container=$vc_md_container
vc_imsm_level=$vc_md_level
vc_imsm_members=$(tr '\n' ' ' < "$vc_actual_members" | sed 's/[[:space:]]*$//')
vc_imsm_members_csv=$(tr '\n' ',' < "$vc_actual_members" | sed 's/,$//')
echo "Ventoy storage: BIOS IMSM RAID scope verified: /dev/$disk (container=/dev/$vc_imsm_container level=$vc_imsm_level members=$vc_imsm_members_csv)"
