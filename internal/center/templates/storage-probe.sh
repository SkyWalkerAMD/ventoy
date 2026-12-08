# Shared by inventory and the final guard, including minimal Debian installers.
vc_blkid_path() (
    # BusyBox blkid treats low-level options as filenames and can return 0
    # without examining anything. Use an absolute path to bypass ash applets.
    for vc_binary in "$(command -v blkid)" /sbin/blkid /usr/sbin/blkid; do
        case "$vc_binary" in /*) ;; *) continue;; esac
        [ -x "$vc_binary" ] || continue
        vc_version=$(LC_ALL=C "$vc_binary" -V 2>/dev/null) || continue
        case "$vc_version" in 'blkid from util-linux '*|'blkid from util-linux-ng '*)
            printf '%s\n' "$vc_binary"; exit 0;;
        esac
    done
    exit 1
)

vc_disk_location() (
    vc_block=$1; vc_properties=$2; vc_transport=$3
    vc_path=$(readlink -f "$vc_block") || { echo unknown; exit; }
    vc_bus=$(printf '%s\n' "$vc_properties" | sed -n 's/^ID_BUS=//p')
    vc_id_path=$(printf '%s\n' "$vc_properties" | sed -n 's/^ID_PATH=//p')
    case "$vc_path:$vc_bus:$vc_transport" in */usb[0-9]*/*|*:usb:*|*:usb) echo external; exit;; esac
    case "$vc_path:$vc_id_path" in
        */rport-*/*|*/fc_remote_ports/*|*/session[0-9]*/*|*/virtual/*|*-fc-*|*-iscsi-*|*-fcoe-*) echo unknown; exit;;
    esac
    vc_host=$(printf '%s\n' "$vc_path" | sed -n 's@.*/\(host[0-9][0-9]*\)/.*@\1@p')
    if [ -n "$vc_host" ] && [ -d "/sys/class/fc_host/$vc_host" ]; then echo unknown; exit; fi
    for vc_link in "$vc_bus" "$vc_transport"; do
        case "$vc_link" in iscsi|fc|fcoe|tcp|rdma|fibre_channel) echo unknown; exit;; esac
    done
    if printf '%s\n' "$vc_properties" | grep -Eq '^(DM_MULTIPATH_DEVICE_PATH=1|ID_FS_TYPE=mpath_member)$'; then echo unknown; exit; fi
    for vc_uuid in "$vc_block"/holders/*/dm/uuid; do
        [ -e "$vc_uuid" ] || continue
        vc_value=$(cat "$vc_uuid") || { echo unknown; exit; }
        case "$vc_value" in mpath-*) echo unknown; exit;; esac
    done
    case "$vc_path:$vc_transport" in
        */pci[0-9a-f:]*/*:|*:ata|*:sata|*:sas|*:spi|*:nvme|*:virtio) echo internal;;
        *) echo unknown;;
    esac
)

vc_storage_signature() (
    vc_dev=$1
    vc_result=0
    vc_fs=$(LC_ALL=C "$vc_blkid_bin" -p -o value -s TYPE "$vc_dev" 2>&1) || vc_result=$?
    case "$vc_result" in
        0) case "$vc_fs" in *[!a-zA-Z0-9_.+-]*) exit 1;; esac;;
        2) [ -z "$vc_fs" ] || exit 1;;
        *) exit 1;;
    esac
    if [ -z "$vc_fs" ]; then
        # Empty output, including a partition table with no TYPE, is not
        # sufficient. A combined low-level probe must identify the sector
        # size even on a completely blank disk, and report no probe error.
        [ -b "$vc_dev" ] && [ -r "$vc_dev" ] || exit 1
        vc_evidence=$(LC_ALL=C "$vc_blkid_bin" -p -i -o export -s TYPE -s LOGICAL_SECTOR_SIZE "$vc_dev" 2>&1) || exit 1
        vc_sector=
        while IFS= read -r vc_line; do
            case "$vc_line" in
                LOGICAL_SECTOR_SIZE=*) vc_sector=${vc_line#*=};;
                TYPE=*) vc_fs=${vc_line#*=};;
                DEVNAME=*|'') ;;
                *) exit 1;;
            esac
        done <<VC_EVIDENCE
$vc_evidence
VC_EVIDENCE
        case "$vc_sector" in ''|0*|*[!0-9]*) exit 1;; esac
        case "$vc_fs" in *[!a-zA-Z0-9_.+-]*) exit 1;; esac
    fi
    if [ "$vc_fs" = btrfs ]; then
        # Btrfs can span disks without holders, including an offline member.
        # A mounted Btrfs need not expose the block devno in mountinfo.
        for vc_link in /sys/fs/btrfs/*/devices/"${vc_dev##*/}"; do
            [ ! -e "$vc_link" ] || { echo btrfs; exit; }
        done
        if ! command -v btrfs >/dev/null && command -v anna-install >/dev/null; then
            anna-install btrfs-progs-udeb >/dev/null 2>&1 || { echo btrfs; exit; }
        fi
        vc_super=$(LC_ALL=C btrfs inspect-internal dump-super "$vc_dev" 2>/dev/null) || { echo btrfs; exit; }
        vc_count=$(printf '%s\n' "$vc_super" | sed -n 's/^num_devices[[:space:]]*//p')
        vc_flags=$(printf '%s\n' "$vc_super" | sed -n 's/^flags[[:space:]]*//p')
        [ "$vc_count" = 1 ] && { [ "$vc_flags" = 0x1 ] || [ "$vc_flags" = 0x0 ]; } &&
            printf '%s\n' "$vc_super" | grep -Eq '^csum[[:space:]].*\[match\]$' || { echo btrfs; exit; }
        vc_show=$(LC_ALL=C btrfs filesystem show --raw "$vc_dev" 2>&1) || { echo btrfs; exit; }
        vc_total=$(printf '%s\n' "$vc_show" | sed -n 's/^[[:space:]]*Total devices \([0-9][0-9]*\) FS bytes used .*/\1/p')
        vc_member=$(printf '%s\n' "$vc_show" | sed -n 's/^[[:space:]]*devid[[:space:]].* path //p')
        if [ "$vc_total" = 1 ] && [ -n "$vc_member" ] && [ "$(readlink -f "$vc_member")" = "$vc_dev" ]; then
            echo btrfs_single
        else echo btrfs; fi
    else
        printf '%s\n' "$vc_fs"
    fi
)

vc_disk_signatures() (
    vc_disk=$1
    vc_blkid_bin=$(vc_blkid_path) || exit 1
    vc_storage_signature "/dev/$vc_disk" || exit 1
    for vc_part in "/sys/block/$vc_disk"/"$vc_disk"*; do
        [ ! -f "$vc_part/partition" ] || vc_storage_signature "/dev/${vc_part##*/}" || exit 1
    done
)
