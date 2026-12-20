#!/bin/sh
# Debian Installer has BusyBox and udebs, but no Python runtime.
set -eu
umask 077
export LC_ALL=C
{{.StoragePreview}}
{{template "storage-probe.sh" .}}
report_failure() {
    echo "Ventoy Center stopped: $1" >&2
    if [ "${console_open:-}" = yes ]; then printf '\nVentoy Center stopped: %s\nNo installation will start. Boot PXE again after correcting this condition.\n' "$1" >&9; fi
    [ ! -f /ventoy-manual-preload/support-diagnostic.sh ] || /bin/sh /ventoy-manual-preload/support-diagnostic.sh failure "$1" "$stage" "${2:-1}" || true
}
fail() {
    trap - EXIT
    report_failure "$@"
    exit 1
}
stage=debian-tools
trap 'vc_status=$?; [ "$vc_status" -eq 0 ] || report_failure "Debian installer hook exited at $stage" "$vc_status"' EXIT
work=$(mktemp -d /tmp/ventoy-pxe.XXXXXX)
anna-install wget-udeb || fail 'Cannot load the Debian installer HTTPS client (wget-udeb)'
wget --version | grep -q 'GNU Wget' || fail 'GNU Wget is unavailable in the Debian installer'
anna-install util-linux-udeb || fail 'Cannot load Debian installer storage discovery tools'
vc_blkid_bin=$(vc_blkid_path) || fail 'Debian installer lacks util-linux blkid for storage discovery'
printf '%s' {{sh .CA}} > "$work/ca.crt"
test -s "$work/ca.crt"
printf 'header = Authorization: Bearer %s\n' {{sh .Token}} > "$work/wget.conf"

json_string() {
    # Model strings can contain spaces and quotes. Inventory names and serials
    # are additionally validated below; no field becomes executable shell text.
    printf '"'
    printf '%s' "$1" | tr '\n\r\t' '   ' | sed 's/\\/\\\\/g;s/"/\\"/g'
    printf '"'
}
boot_mac() {
    for arg in $(cat /proc/cmdline); do
        case "$arg" in BOOTIF=01-*) printf '%s\n' "${arg#BOOTIF=01-}" | tr 'A-F-' 'a-f:'; return;; esac
    done
    host=${base#https://}; host=${host%%/*}
    case "$host" in
        \[*) host=${host#\[}; host=${host%%\]*}; family=-6;;
        *) host=${host%%:*}; family=-4;;
    esac
    nic=$(ip "$family" route get "$host" | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n 1)
    case "$nic" in ''|*[!a-zA-Z0-9_.:-]*) fail 'Cannot determine deployment interface';; esac
    cat "/sys/class/net/$nic/address"
}
mdadm_assembled=no
inventory() {
    udevadm settle
    internal_count=0
    has_bios_raid=no
    only_serial=
    only_blocked=
    only_location=
    disk_count=0
    detected_internal=0
    verified_internal=0
    saw_isw=no
    mkdir -p "$work/disks" "$work/phys" "$work/biosraid"
    rm -f "$work"/disks/[0-9]* "$work"/phys/[0-9]* "$work"/biosraid/[0-9]* "$work/phys-by-name"
    : > "$work/phys-by-name"
    phys_count=0
    for block in /sys/block/*; do
        [ -r "$block/size" ] || continue
        name=${block##*/}
        case "$name" in loop*|ram*|zram*|sr*|fd*|dm-*|md*) continue;; esac
        case "$name" in ''|*[!A-Za-z0-9_-]*) fail 'Unexpected block device name';; esac
        sectors=$(cat "$block/size")
        [ "$sectors" -gt 0 ] || continue
        udev_ok=yes
        properties=$(udevadm info --query=property --path="$block") || { properties=; udev_ok=no; }
        disk_serial=$(printf '%s\n' "$properties" | sed -n 's/^ID_SERIAL_SHORT=//p')
        for fallback in "$block/device/serial" "$block/serial"; do
            if [ -z "$disk_serial" ] && [ -r "$fallback" ]; then
                disk_serial=$(sed 's/^[[:space:]]*//;s/[[:space:]]*$//' "$fallback")
            fi
        done
        location=unknown
        if [ "$udev_ok" = yes ]; then location=$(vc_disk_location "$block" "$properties" ''); fi
        [ "$(cat "$block/removable")" = 0 ] || location=external
        blocked=
        storage_blocked=
        [ "$location" = internal ] || blocked='External or unknown connection'
        [ "$(cat "$block/ro")" = 0 ] || blocked='Read-only disk'
        case "$disk_serial" in ''|*[!A-Za-z0-9_.:/-]*) blocked='Missing or unsupported disk_serial';; esac
        [ "${#disk_serial}" -le 120 ] || blocked='Unsupported disk_serial length'
        for node in "$block" "$block"/"$name"*; do
            [ "$node" = "$block" ] || [ -f "$node/partition" ] || continue
            if [ ! -r "$node/dev" ]; then blocked='Cannot verify storage device'; continue; fi
            minor=$(cat "$node/dev")
            # Debian 10's installer omits awk. Read the mount device field
            # with shell builtins so missing utilities cannot hide a mount.
            while read -r mount_id parent_id mounted_dev mount_rest; do
                [ "$mounted_dev" != "$minor" ] || blocked='Mounted disk'
            done < /proc/self/mountinfo
            dev="/dev/${node##*/}"
            sed '1d;s/[[:space:]].*//' /proc/swaps > "$work/swaps"
            while read -r swap; do
                [ "$(readlink -f "$swap")" != "$dev" ] || printf '%s\n' "$dev" > "$work/active-swap"
            done < "$work/swaps"
            if [ -f "$work/active-swap" ]; then storage_blocked='Active swap'; rm -f "$work/active-swap"; fi
            for holder in "$node"/holders/*; do [ ! -e "$holder" ] || storage_blocked='Active RAID or LVM'; done
            if ! fs=$(vc_storage_signature "$dev"); then blocked='Cannot verify storage signatures'; continue; fi
            case "$fs" in
                isw_raid_member)
                    saw_isw=yes
                    [ -n "$blocked" ] || blocked="Unsupported storage metadata: $fs";;
                ddf_raid_member|zfs_member|bcache|btrfs|mpath_member)
                    [ -n "$blocked" ] || blocked="Unsupported storage metadata: $fs";;
                LVM2_member|linux_raid_member) storage_blocked='Existing LVM or RAID';;
            esac
        done
        # A rebuild may replace old LVM/RAID, never a mounted/read-only disk.
        [ -n "$blocked" ] || blocked=$storage_blocked
        model=$(printf '%s\n' "$properties" | sed -n 's/^ID_MODEL=//p' | cut -c1-120)
        phys_count=$((phys_count + 1))
        # Fixed lines are data only, never sourced or evaluated as shell code.
        printf '%s\n' "$name" "$disk_serial" "$((sectors / 2097152))" "$model" "$blocked" "$location" "$((sectors * 512))" "" "" > "$work/phys/$phys_count"
        printf '%s|%s|%s|%s\n' "$name" "$disk_serial" "$location" "$blocked" >> "$work/phys-by-name"
    done
    if [ "$saw_isw" = yes ] && [ "$mdadm_assembled" != yes ]; then
        have_imsm=no
        for md_check in /sys/block/md*; do
            [ -r "$md_check/md/metadata_version" ] || continue
            if [ "$(cat "$md_check/md/metadata_version" 2>/dev/null || true)" = external:imsm ]; then
                have_imsm=yes
                break
            fi
        done
        if [ "$have_imsm" = no ]; then
            if ! command -v mdadm >/dev/null 2>&1; then
                anna-install mdadm-udeb >/dev/null 2>&1 || true
            fi
            if command -v mdadm >/dev/null 2>&1; then
                mkdir -p /dev/md
                mdadm --assemble --scan >/dev/null 2>&1 || true
                udevadm settle >/dev/null 2>&1 || true
            fi
        fi
        mdadm_assembled=yes
    fi
    bios_count=0
    for block in /sys/block/md*; do
        [ -d "$block/md" ] && [ -r "$block/size" ] && [ -r "$block/md/metadata_version" ] || continue
        name=${block##*/}
        case "$name" in md[0-9]*) ;; *) continue;; esac
        sectors=$(cat "$block/size")
        case "$sectors" in ''|0|*[!0-9]*) continue;; esac
        meta=$(cat "$block/md/metadata_version")
        case "$meta" in external:*) ;; *) continue;; esac
        cont=${meta#external:}; cont=${cont#/}; cont=${cont#-}; cont=${cont%%/*}
        case "$cont" in md[0-9]*) ;; *) continue;; esac
        [ "$cont" != "$name" ] && [ -r "/sys/block/$cont/md/metadata_version" ] || continue
        [ "$(cat "/sys/block/$cont/md/metadata_version")" = external:imsm ] || continue
        if ! command -v mdadm >/dev/null 2>&1; then
            anna-install mdadm-udeb >/dev/null 2>&1 || true
        fi
        command -v mdadm >/dev/null 2>&1 || continue
        size_bytes=$((sectors * 512))
        blocked=
        storage_blocked=
        location=internal
        disk_serial=
        level=$(cat "$block/md/level" 2>/dev/null || true)
        degraded=
        if [ -r "$block/md/degraded" ]; then degraded=$(cat "$block/md/degraded" 2>/dev/null || echo 1); fi
        array_state=$(cat "$block/md/array_state" 2>/dev/null || true)
        if LC_ALL=C mdadm --detail --export "/dev/$name" > "$work/md-export" 2>/dev/null && \
           LC_ALL=C mdadm --detail --export "/dev/$cont" > "$work/cont-export" 2>/dev/null; then
            md_uuid=$(sed -n 's/^MD_UUID=//p' "$work/md-export" | tr A-F a-f)
            md_cont=$(sed -n 's/^MD_CONTAINER=//p' "$work/md-export")
            cont_meta=$(sed -n 's/^MD_METADATA=//p' "$work/cont-export")
            case "$md_uuid" in
                ''|*[!0-9a-f:]*) ;;
                *) if [ "${#md_uuid}" -ge 8 ] && [ "${#md_uuid}" -le 80 ]; then disk_serial="imsm:$md_uuid"; fi;;
            esac
            if [ "$cont_meta" != imsm ]; then
                blocked='BIOS RAID container is not Intel IMSM'
            elif [ -z "$md_cont" ] || [ "$(readlink -f "$md_cont")" != "$(readlink -f "/dev/$cont")" ]; then
                blocked='BIOS RAID container identity mismatch'
            fi
        else
            blocked='Cannot inspect BIOS RAID metadata'
        fi
        : > "$work/md-members"
        : > "$work/md-slave-names"
        member_ok=yes
        member_count=0
        slave_count=0
        for slave in "$block"/slaves/*; do
            if [ ! -e "$slave" ]; then member_ok=no; break; fi
            slave_count=$((slave_count + 1))
            sreal=$(readlink -f "$slave") || { member_ok=no; continue; }
            if [ -f "$sreal/partition" ]; then member_ok=no; continue; fi
            sname=${sreal##*/}
            printf '%s\n' "$sname" >> "$work/md-slave-names"
            m_matched=no
            while IFS='|' read -r pn ps pl pb; do
                if [ "$pn" = "$sname" ]; then
                    m_matched=yes
                    case "$ps" in
                        ''|imsm:*|*[!A-Za-z0-9_.:/-]*) member_ok=no;;
                        *)
                            if [ "${#ps}" -le 120 ]; then
                                printf '%s\n' "$ps" >> "$work/md-members"
                                member_count=$((member_count + 1))
                            else
                                member_ok=no
                            fi;;
                    esac
                    if [ "$pl" != internal ]; then member_ok=no; fi
                    case "$pb" in ''|'Unsupported storage metadata: isw_raid_member') ;; *) member_ok=no;; esac
                    break
                fi
            done < "$work/phys-by-name"
            [ "$m_matched" = yes ] || member_ok=no
        done
        LC_ALL=C sort -u "$work/md-members" > "$work/md-members.sorted"
        LC_ALL=C sort -u "$work/md-slave-names" > "$work/md-slave-names.sorted"
        uniq_count=$(wc -l < "$work/md-members.sorted" | tr -d ' ')
        if [ "$member_ok" != yes ] || [ "$slave_count" -lt 2 ] || [ "$member_count" != "$slave_count" ] || [ "$uniq_count" != "$member_count" ]; then
            location=unknown
            [ -n "$blocked" ] || blocked='BIOS RAID member is external, read-only or unverified'
        fi
        if [ -z "$blocked" ]; then
            : > "$work/cont-slave-names"
            has_cont_slaves=no
            for cslave in "/sys/block/$cont"/slaves/*; do
                [ -e "$cslave" ] || continue
                has_cont_slaves=yes
                creal=$(readlink -f "$cslave") || continue
                printf '%s\n' "${creal##*/}" >> "$work/cont-slave-names"
            done
            if [ "$has_cont_slaves" = yes ]; then
                LC_ALL=C sort -u "$work/cont-slave-names" > "$work/cont-slave-names.sorted"
                cmp -s "$work/md-slave-names.sorted" "$work/cont-slave-names.sorted" || blocked='Multi-volume or spare-bearing BIOS RAID container is not supported'
            fi
        fi
        if [ -z "$blocked" ]; then
            for other_md in /sys/block/md*; do
                [ -r "$other_md/md/metadata_version" ] || continue
                oname=${other_md##*/}
                [ "$oname" != "$name" ] && [ "$oname" != "$cont" ] || continue
                ometa=$(cat "$other_md/md/metadata_version" 2>/dev/null || true)
                case "$ometa" in external:*) ;; *) continue;; esac
                orest=${ometa#external:}; orest=${orest#/}; orest=${orest#-}
                if [ "${orest%%/*}" = "$cont" ]; then
                    blocked='Multi-volume or spare-bearing BIOS RAID container is not supported'
                    break
                fi
            done
        fi
        if [ -z "$blocked" ]; then
            if [ "$(cat "$block/ro")" != 0 ]; then blocked='Read-only BIOS RAID volume';
            elif [ -z "$disk_serial" ]; then blocked='Missing or unsupported BIOS RAID UUID';
            else
                case "$level" in raid0|raid1|raid5|raid10) ;; *) blocked="Unsupported BIOS RAID level: ${level:-unknown}";; esac
            fi
        fi
        if [ -z "$blocked" ]; then
            if [ -n "$degraded" ] && [ "$degraded" != 0 ]; then
                blocked='BIOS RAID volume is degraded or inactive'
            elif [ -z "$degraded" ] && [ "$level" != raid0 ]; then
                blocked='BIOS RAID volume is degraded or inactive'
            else
                case "$array_state" in clean|active|active-idle|read-auto|write-pending) ;; *) blocked='BIOS RAID volume is degraded or inactive';; esac
            fi
        fi
        if [ -z "$blocked" ] && [ "$size_bytes" -lt 120000000000 ]; then
            blocked='BIOS RAID volume is smaller than 120 GB'
        fi
        if [ -z "$blocked" ]; then
            for node in "$block" "$block"/"$name"*; do
                [ "$node" = "$block" ] || [ -f "$node/partition" ] || continue
                if [ ! -r "$node/dev" ]; then blocked='Cannot verify storage device'; continue; fi
                minor=$(cat "$node/dev")
                while read -r mount_id parent_id mounted_dev mount_rest; do
                    [ "$mounted_dev" != "$minor" ] || blocked='Mounted disk'
                done < /proc/self/mountinfo
                dev="/dev/${node##*/}"
                sed '1d;s/[[:space:]].*//' /proc/swaps > "$work/swaps"
                while read -r swap; do
                    [ "$(readlink -f "$swap")" != "$dev" ] || printf '%s\n' "$dev" > "$work/active-swap"
                done < "$work/swaps"
                if [ -f "$work/active-swap" ]; then storage_blocked='Active swap'; rm -f "$work/active-swap"; fi
                for holder in "$node"/holders/*; do [ ! -e "$holder" ] || storage_blocked='Active RAID or LVM'; done
                if ! fs=$(vc_storage_signature "$dev"); then blocked='Cannot verify storage signatures'; continue; fi
                case "$fs" in
                    isw_raid_member|ddf_raid_member|zfs_member|bcache|btrfs|mpath_member|linux_raid_member)
                        [ -n "$blocked" ] || blocked="Unsupported storage metadata: $fs";;
                    LVM2_member) storage_blocked='Existing LVM or RAID';;
                esac
            done
            [ -n "$blocked" ] || blocked=$storage_blocked
        fi
        if [ "$uniq_count" -ge 2 ] && [ "$uniq_count" = "$member_count" ]; then
            members_space=$(tr '\n' ' ' < "$work/md-members.sorted" | sed 's/[[:space:]]*$//')
            members_csv=$(tr '\n' ',' < "$work/md-members.sorted" | sed 's/,$//')
            level_upper=$(printf '%s' "${level:-raid}" | tr a-z A-Z)
            model=$(printf 'Intel IMSM %s (%s; members: %s)' "$level_upper" "$name" "$members_csv" | cut -c1-120)
            bios_count=$((bios_count + 1))
            printf '%s\n' "$name" "$disk_serial" "$((sectors / 2097152))" "$model" "$blocked" "$location" "$size_bytes" "bios-raid-imsm" "$members_space" > "$work/biosraid/$bios_count"
        fi
    done
    printf '{"version":2,"mac":"%s","firmware":"%s","disks":[' "$mac" "$firmware"
    separator=
    for group in biosraid phys; do
        g_idx=1
        g_max=$phys_count
        [ "$group" != biosraid ] || g_max=$bios_count
        while [ "$g_idx" -le "$g_max" ]; do
            src="$work/$group/$g_idx"
            g_idx=$((g_idx + 1))
            disk_count=$((disk_count + 1))
            cp "$src" "$work/disks/$disk_count"
            name=$(sed -n '1p' "$src")
            disk_serial=$(sed -n '2p' "$src")
            model=$(sed -n '4p' "$src")
            blocked=$(sed -n '5p' "$src")
            location=$(sed -n '6p' "$src")
            size_bytes=$(sed -n '7p' "$src")
            kind=$(sed -n '8p' "$src")
            members_space=$(sed -n '9p' "$src")
            if [ "$kind" = bios-raid-imsm ]; then has_bios_raid=yes; fi
            if [ "$location" != external ]; then
                internal_count=$((internal_count + 1))
                only_serial=$disk_serial
                only_blocked=$blocked
                only_location=$location
            fi
            if [ "$location" = internal ]; then
                detected_internal=$((detected_internal + 1))
                if [ -n "$disk_serial" ]; then
                    verified_internal=$((verified_internal + 1))
                fi
            fi
            printf '%s{"name":"%s","serial":' "$separator" "$name"
            json_string "$disk_serial"
            printf ',"model":'; json_string "$model"
            printf ',"size":%s,"blocked":' "$size_bytes"; json_string "$blocked"
            printf ',"location":"%s"' "$location"
            if [ "$kind" = bios-raid-imsm ]; then
                printf ',"kind":"bios-raid-imsm","member_serials":['
                m_sep=
                for ms in $members_space; do
                    printf '%s' "$m_sep"; json_string "$ms"
                    m_sep=,
                done
                printf ']'
            fi
            printf '}'
            separator=,
        done
    done
    printf ']}\n'
}
switch_console() {
    if command -v chvt >/dev/null 2>&1; then
        chvt "$1"
    else
        # Debian 10/11 omit chvt too. The Linux console driver's private CSI
        # sequence switches VTs without adding packages to the installer.
        # console_codes(4): ESC [ 12 ; n ] brings console n to the front.
        printf '\033[12;%s]' "$1" >&9
    fi
}
open_console() {
    [ "${console_open:-}" != yes ] || return 0
    # d-i has no systemd/getty on VT9. Keep input separate from debconf and
    # from early_command's redirected stdin. cdebconf owns fd 3 and preserves
    # original stdio on 4-6; leave those descriptors intact for preseed loading.
    exec 8</dev/tty9 9>/dev/tty9
    console_open=yes
    # Debian 10/11's minimal BusyBox omits stty. An unused VT starts with
    # canonical input and echo; reset it explicitly where stty is available.
    if command -v stty >/dev/null 2>&1; then stty sane <&8; fi
    switch_console 9
    printf '\nVentoy Center - PXE automatic installation\nSystem: %s\nBoot MAC: %s\n\n' {{sh .PXEISO}} "$mac" >&9
}
choose_filesystem() {
    printf 'Filesystem for /, /tmp, /var and /home:\n1. ext4\n2. XFS\n/boot stays ext4; EFI stays FAT32.\n' >&9
    fs_attempt=1
    while [ "$fs_attempt" -le 3 ]; do
        printf 'Select 1/ext4 or 2/xfs; Enter keeps %s; q cancels. Attempt %s/3: ' "$filesystem" "$fs_attempt" >&9
        IFS= read -r fs_value <&8 || fail 'Console input closed; no filesystem selected'
        fs_value=$(printf '%s' "$fs_value" | tr A-Z a-z)
        case "$fs_value" in
            '') return;;
            1|ext4) filesystem=ext4; return;;
            2|xfs) filesystem=xfs; return;;
            q) fail 'Installation canceled at the console';;
        esac
        printf 'Invalid filesystem. No disk has been erased.\n' >&9
        fs_attempt=$((fs_attempt + 1))
    done
    fail 'No valid filesystem selected after 3 attempts'
}
propose_auto_raid() {
    ar_accepted=no
    ar_mode=
    ar_disks=
    ar_status=
    if [ "$policy" != single-or-console ]; then return 0; fi
    ar_bios_count=0
    ar_bios_row=
    ar_phys_count=0
    ar_phys1=
    ar_phys2=
    ar_unknown_count=0
    ar_onboard_meta=no
    : > "$work/ar-serials"
    ar_i=1
    while [ "$ar_i" -le "$disk_count" ]; do
        ar_row="$work/disks/$ar_i"
        ar_ser=$(sed -n '2p' "$ar_row")
        ar_blk=$(sed -n '5p' "$ar_row")
        ar_loc=$(sed -n '6p' "$ar_row")
        ar_kind=$(sed -n '8p' "$ar_row")
        if [ -n "$ar_ser" ]; then printf '%s\n' "$ar_ser" >> "$work/ar-serials"; fi
        if [ "$ar_kind" = bios-raid-imsm ]; then
            ar_bios_count=$((ar_bios_count + 1))
            ar_bios_row=$ar_row
        elif [ -n "$ar_kind" ]; then
            ar_unknown_count=$((ar_unknown_count + 1))
        elif [ "$ar_loc" = internal ]; then
            ar_phys_count=$((ar_phys_count + 1))
            if [ "$ar_phys_count" -eq 1 ]; then ar_phys1=$ar_row; fi
            if [ "$ar_phys_count" -eq 2 ]; then ar_phys2=$ar_row; fi
            case "$ar_blk" in *isw_raid_member*|*ddf_raid_member*) ar_onboard_meta=yes;; esac
        elif [ "$ar_loc" != external ]; then
            ar_unknown_count=$((ar_unknown_count + 1))
        fi
        ar_i=$((ar_i + 1))
    done
    if [ "$ar_bios_count" -gt 0 ]; then
        if [ "$ar_bios_count" -gt 1 ]; then
            ar_status='Multiple BIOS RAID volumes detected; select target manually.'
        elif [ "$ar_unknown_count" -gt 0 ]; then
            ar_status='BIOS RAID detected alongside unverified storage; select target manually.'
        else
            ar_bser=$(sed -n '2p' "$ar_bios_row")
            ar_bblk=$(sed -n '5p' "$ar_bios_row")
            ar_bloc=$(sed -n '6p' "$ar_bios_row")
            ar_bsize=$(sed -n '7p' "$ar_bios_row")
            ar_bmem=$(sed -n '9p' "$ar_bios_row")
            ar_bok=yes
            case "$ar_bblk" in ''|'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') ;; *) ar_bok=no;; esac
            case "$ar_bser" in imsm:*) ;; *) ar_bok=no;; esac
            case "$ar_bsize" in ''|*[!0-9]*) ar_bok=no;; *) if [ "$ar_bsize" -lt 120000000000 ]; then ar_bok=no; fi;; esac
            if [ "$ar_bloc" != internal ] || [ -z "$ar_bmem" ]; then ar_bok=no; fi
            if [ -n "$ar_bser" ] && [ "$(grep -Fxc -- "$ar_bser" "$work/ar-serials" || true)" != 1 ]; then ar_bok=no; fi
            ar_mcount=0
            for ar_ms in $ar_bmem; do
                ar_mcount=$((ar_mcount + 1))
            done
            if [ "$ar_mcount" -lt 2 ] || [ "$ar_mcount" -gt 16 ]; then ar_bok=no; fi
            if [ "$ar_bok" != yes ]; then
                ar_status='BIOS RAID detected, but target is not eligible for automatic selection.'
            elif [ "$ar_phys_count" -ne "$ar_mcount" ]; then
                ar_status='BIOS RAID detected with additional internal disk(s); select target manually.'
            else
                ar_pm_ok=yes
                ar_j=1
                while [ "$ar_j" -le "$disk_count" ]; do
                    ar_pr="$work/disks/$ar_j"
                    if [ -z "$(sed -n '8p' "$ar_pr")" ] && [ "$(sed -n '6p' "$ar_pr")" = internal ]; then
                        ar_pser=$(sed -n '2p' "$ar_pr")
                        ar_pblk=$(sed -n '5p' "$ar_pr")
                        case " $ar_bmem " in *" $ar_pser "*) ;; *) ar_pm_ok=no;; esac
                        case "$ar_pblk" in ''|'Unsupported storage metadata: isw_raid_member') ;; *) ar_pm_ok=no;; esac
                        if [ -z "$ar_pser" ] || [ "$(grep -Fxc -- "$ar_pser" "$work/ar-serials" || true)" != 1 ]; then ar_pm_ok=no; fi
                    fi
                    ar_j=$((ar_j + 1))
                done
                if [ "$ar_pm_ok" = yes ]; then
                    ar_mode=bios-raid-imsm
                    ar_disks="$ar_bser $ar_bmem"
                    ar_status='Onboard Intel IMSM BIOS RAID detected; will preserve RAID metadata.'
                else
                    ar_status='BIOS RAID detected, but physical member verification failed; select target manually.'
                fi
            fi
        fi
    elif [ "$ar_unknown_count" -gt 0 ]; then
        ar_status='Unverified or unknown-location storage detected; select target manually.'
    elif [ "$ar_onboard_meta" = yes ]; then
        ar_status='Onboard RAID metadata detected without a healthy logical volume; check BIOS RAID settings.'
    elif [ "$ar_phys_count" -ge 2 ]; then
        ar_data_count=0
        ar_pair_ok=yes
        if [ "$ar_phys_count" -gt 2 ]; then
            : > "$work/ar-phys-sorted"
            ar_j=1
            while [ "$ar_j" -le "$disk_count" ]; do
                ar_pr="$work/disks/$ar_j"
                if [ -z "$(sed -n '8p' "$ar_pr")" ] && [ "$(sed -n '6p' "$ar_pr")" = internal ]; then
                    ar_psz=$(sed -n '7p' "$ar_pr")
                    case "$ar_psz" in ''|*[!0-9]*) ar_psz=0;; esac
                    printf '%020d %04d %s\n' "$ar_psz" "$ar_j" "$ar_pr" >> "$work/ar-phys-sorted"
                fi
                ar_j=$((ar_j + 1))
            done
            LC_ALL=C sort "$work/ar-phys-sorted" > "$work/ar-phys-sorted.out"
            read -r ar_z0 ar_i0 ar_r0 <<VC_AR0
$(sed -n '1p' "$work/ar-phys-sorted.out")
VC_AR0
            read -r ar_z1 ar_i1 ar_r1 <<VC_AR1
$(sed -n '2p' "$work/ar-phys-sorted.out")
VC_AR1
            read -r ar_z2 ar_i2 ar_r2 <<VC_AR2
$(sed -n '3p' "$work/ar-phys-sorted.out")
VC_AR2
            # Strip leading zeros safely so POSIX arithmetic never treats sizes as octal.
            ar_s0=$(printf '%s' "$ar_z0" | sed 's/^0*//'); ar_s0=${ar_s0:-0}
            ar_s1=$(printf '%s' "$ar_z1" | sed 's/^0*//'); ar_s1=${ar_s1:-0}
            ar_s2=$(printf '%s' "$ar_z2" | sed 's/^0*//'); ar_s2=${ar_s2:-0}
            ar_n0=$(printf '%s' "$ar_i0" | sed 's/^0*//'); ar_n0=${ar_n0:-0}
            ar_n1=$(printf '%s' "$ar_i1" | sed 's/^0*//'); ar_n1=${ar_n1:-0}
            if [ "$ar_s0" -le 0 ] || [ "$ar_s1" -le 0 ] || [ "$((ar_s1 - ar_s0))" -gt "$((ar_s0 / 10))" ] || [ "$ar_s2" -le "$ar_s1" ] || [ "$((ar_s2 - ar_s1))" -le "$((ar_s1 / 2))" ]; then
                ar_pair_ok=no
                ar_status="No onboard BIOS RAID detected ($ar_phys_count internal disks found without a unique smallest OS pair; select target manually)."
            else
                if [ "$ar_n0" -lt "$ar_n1" ]; then
                    ar_phys1=$ar_r0; ar_phys2=$ar_r1
                else
                    ar_phys1=$ar_r1; ar_phys2=$ar_r0
                fi
                ar_data_count=$((ar_phys_count - 2))
            fi
        fi
        if [ "$ar_pair_ok" = yes ]; then
            ar_rok=yes
            for ar_pr in "$ar_phys1" "$ar_phys2"; do
                ar_pser=$(sed -n '2p' "$ar_pr")
                ar_pblk=$(sed -n '5p' "$ar_pr")
                ar_psize=$(sed -n '7p' "$ar_pr")
                case "$ar_pblk" in ''|'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') ;; *) ar_rok=no;; esac
                case "$ar_pser" in ''|imsm:*|*[!A-Za-z0-9_.:/-]*) ar_rok=no;; esac
                case "$ar_psize" in ''|*[!0-9]*) ar_rok=no;; *) if [ "$ar_psize" -lt 120000000000 ]; then ar_rok=no; fi;; esac
                if [ "${#ar_pser}" -gt 120 ]; then ar_rok=no; fi
                if [ -n "$ar_pser" ] && [ "$(grep -Fxc -- "$ar_pser" "$work/ar-serials" || true)" != 1 ]; then ar_rok=no; fi
            done
            ar_ser1=$(sed -n '2p' "$ar_phys1")
            ar_ser2=$(sed -n '2p' "$ar_phys2")
            if [ "$ar_ser1" = "$ar_ser2" ]; then ar_rok=no; fi
            if [ "$ar_rok" != yes ]; then
                ar_status='No onboard BIOS RAID detected (candidate OS pair is not eligible for automatic software RAID1).'
            else
                ar_s1=$(sed -n '7p' "$ar_phys1")
                ar_s2=$(sed -n '7p' "$ar_phys2")
                ar_lo=$ar_s1; ar_hi=$ar_s2
                if [ "$ar_lo" -gt "$ar_hi" ]; then ar_lo=$ar_s2; ar_hi=$ar_s1; fi
                if [ "$ar_phys_count" -eq 2 ] && [ "$((ar_hi - ar_lo))" -gt "$((ar_lo / 10))" ]; then
                    ar_status='No onboard BIOS RAID detected (2 internal disks differ in capacity by >10%; select manually or press r for RAID1 + LVM).'
                else
                    ar_mode=raid1-lvm
                    ar_disks="$ar_ser1 $ar_ser2"
                    if [ "$ar_data_count" -gt 0 ]; then
                        ar_status="No onboard BIOS RAID detected; 2 smallest matching OS disks eligible for software RAID1 + LVM ($ar_data_count larger data disk(s) left untouched)."
                    else
                        ar_status='No onboard BIOS RAID detected; 2 matching internal disks eligible for automatic software RAID1 + LVM.'
                    fi
                fi
            fi
        fi
    fi
    if [ "${server_has_rec:-no}" = yes ]; then
        if [ "${server_rec_mode:-}" != "$ar_mode" ] || [ "${server_rec_disks:-}" != "$ar_disks" ]; then
            ar_orig_mode=$ar_mode
            ar_mode=
            ar_disks=
            if [ -z "${server_rec_mode:-}" ]; then
                if [ -n "${server_raid_status:-}" ]; then
                    ar_status=$server_raid_status
                else
                    ar_status='Controller and client RAID recommendation differed; select target manually.'
                fi
            elif [ -n "$ar_orig_mode" ] || [ -z "$ar_status" ]; then
                ar_status='Controller and client RAID recommendation differed; select target manually.'
            fi
        fi
    fi
    if [ -z "$ar_mode" ]; then return 0; fi
    printf '\nRAID Status: %s\n' "$ar_status" >&9
    if [ "$ar_mode" = bios-raid-imsm ]; then
        ar_bser=$(sed -n '2p' "$ar_bios_row")
        ar_bmem=$(sed -n '9p' "$ar_bios_row")
        printf 'Proposed Plan: BIOS RAID (Intel IMSM) volume (preserves RAID metadata)\n' >&9
        printf 'Target: /dev/%s  %s GiB  %s  SERIAL=%s\nMembers: %s\n' "$(sed -n '1p' "$ar_bios_row")" "$(sed -n '3p' "$ar_bios_row")" "$(sed -n '4p' "$ar_bios_row")" "$ar_bser" "$ar_bmem" >&9
        if [ -n "$(sed -n '5p' "$ar_bios_row")" ]; then
            printf 'Old partitions, swap and LVM/RAID on this BIOS RAID volume will be removed after membership checks.\n' >&9
        fi
        vc_preview "$(sed -n '7p' "$ar_bios_row")" "$filesystem" "$firmware" BIOS-RAID-IMSM >&9 || fail 'Cannot fit the partition layout'
        printf '\nALL DATA ON THIS BIOS RAID VOLUME WILL BE ERASED. The Intel IMSM RAID container and member metadata will be preserved.\n' >&9
    else
        ar_s1=$(sed -n '7p' "$ar_phys1"); ar_s2=$(sed -n '7p' "$ar_phys2")
        ar_cap=$ar_s1
        if [ "$ar_s2" -lt "$ar_cap" ]; then ar_cap=$ar_s2; fi
        printf 'Proposed Plan: Software RAID1 mirror + LVM (2 matching internal disks)\n' >&9
        printf 'Member 1: /dev/%s  %s GiB  %s  SERIAL=%s  %s\n' "$(sed -n '1p' "$ar_phys1")" "$(sed -n '3p' "$ar_phys1")" "$(sed -n '4p' "$ar_phys1")" "$ar_ser1" "$(sed -n '5p' "$ar_phys1")" >&9
        printf 'Member 2: /dev/%s  %s GiB  %s  SERIAL=%s  %s\n' "$(sed -n '1p' "$ar_phys2")" "$(sed -n '3p' "$ar_phys2")" "$(sed -n '4p' "$ar_phys2")" "$ar_ser2" "$(sed -n '5p' "$ar_phys2")" >&9
        if [ "${ar_data_count:-0}" -gt 0 ]; then
            ar_k=1
            while [ "$ar_k" -le "$disk_count" ]; do
                ar_dr="$work/disks/$ar_k"
                if [ "$ar_dr" != "$ar_phys1" ] && [ "$ar_dr" != "$ar_phys2" ] && [ -z "$(sed -n '8p' "$ar_dr")" ] && [ "$(sed -n '6p' "$ar_dr")" = internal ]; then
                    printf 'Data disk left untouched: /dev/%s  %s GiB  SERIAL=%s\n' "$(sed -n '1p' "$ar_dr")" "$(sed -n '3p' "$ar_dr")" "$(sed -n '2p' "$ar_dr")" >&9
                fi
                ar_k=$((ar_k + 1))
            done
        fi
        vc_preview "$ar_cap" "$filesystem" "$firmware" RAID1-LVM >&9 || fail 'Cannot fit the partition layout'
        printf '\nALL DATA ON BOTH SELECTED DISKS WILL BE ERASED.\nRebuild RAID1 mirror + LVM; capacity approximately the smaller disk.\n' >&9
    fi
    attempt=1
    while [ "$attempt" -le 3 ]; do
        if [ "$ar_mode" = bios-raid-imsm ]; then
            printf 'Type yes to erase this BIOS RAID volume and install, m for manual disk menu, or no / q to cancel. Attempt %s/3: ' "$attempt" >&9
        else
            printf 'Type yes to erase BOTH disks and install RAID1 + LVM, m for manual disk menu, or no / q to cancel. Attempt %s/3: ' "$attempt" >&9
        fi
        IFS= read -r value <&8 || fail 'Console input closed; no erase confirmation'
        value=$(printf '%s' "$value" | tr A-Z a-z)
        case "$value" in
            yes)
                if [ "$ar_mode" = bios-raid-imsm ]; then
                    serial=$(sed -n '2p' "$ar_bios_row")
                    bios_members=$(sed -n '9p' "$ar_bios_row")
                    confirmation="ERASE BIOSRAID $serial $bios_members"
                    members_json=$(json_string "$serial")
                    for ms in $bios_members; do
                        members_json="$members_json,$(json_string "$ms")"
                    done
                    storage_plan=$(printf ',"storage_plan":{"mode":"bios-raid-imsm","disk_serials":[%s]}' "$members_json")
                else
                    serial=$ar_ser1
                    confirmation="ERASE RAID1 $ar_ser1 $ar_ser2"
                    storage_plan=$(printf ',"storage_plan":{"mode":"raid1-lvm","disk_serials":["%s","%s"]}' "$ar_ser1" "$ar_ser2")
                fi
                ar_accepted=yes
                return 0;;
            m)
                printf 'Switching to manual disk selection menu. Nothing has been erased.\n' >&9
                return 0;;
            no|q) fail 'Installation canceled at the console';;
        esac
        printf 'Please type yes, m, no or q. Empty Enter does not confirm. Nothing has been erased.\n' >&9
        attempt=$((attempt + 1))
    done
    fail 'Erase confirmation did not match after 3 attempts'
}
choose_disk() {
    open_console
    ar_accepted=no
    propose_auto_raid
    if [ "$ar_accepted" = yes ]; then
        return
    fi
    if [ -n "$ar_status" ]; then
        printf 'RAID Status: %s\n' "$ar_status" >&9
    fi
    printf 'Select the installation disk. Kernel will be locked; automatic updates disabled.\n' >&9
    index=1
    while [ "$index" -le "$disk_count" ]; do
        row="$work/disks/$index"
        status=$(sed -n '5p' "$row")
        row_kind=$(sed -n '8p' "$row")
        if [ "$row_kind" = bios-raid-imsm ]; then
            case "$status" in
                '') status='BIOS RAID volume: select to install (preserves RAID metadata)';;
                'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') status='BIOS RAID volume (old OS/swap): select to reinstall (preserves RAID metadata)';;
            esac
        else
            case "$status" in 'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') status='Old storage: select to rebuild after membership checks';; esac
        fi
        printf '%s. /dev/%s  %s GiB  %s  SERIAL=%s  %s\n' "$index" "$(sed -n '1p' "$row")" "$(sed -n '3p' "$row")" "$(sed -n '4p' "$row")" "$(sed -n '2p' "$row")" "$status" >&9
        index=$((index + 1))
    done
    serial=
    bios_raid=no
    bios_members=
    attempt=1
    while [ "$attempt" -le 3 ]; do
        printf '\nSelect disk number, r for TWO-DISK RAID1 + LVM, or q to cancel. Attempt %s/3: ' "$attempt" >&9
        IFS= read -r value <&8 || fail 'Console input closed; no disk selected'
        attempt=$((attempt + 1))
        case "$value" in q|Q) fail 'Installation canceled at the console';; esac
        case "$value" in r|R) choose_raid; return;; esac
        # Match the printed numbers as strings, without arithmetic on input.
        index=1; selected=
        while [ "$index" -le "$disk_count" ]; do
            if [ "$value" = "$index" ]; then selected="$work/disks/$index"; break; fi
            index=$((index + 1))
        done
        if [ -z "$selected" ]; then printf 'Invalid disk number. Nothing has been erased.\n' >&9; continue; fi
        blocked=$(sed -n '5p' "$selected")
        sel_kind=$(sed -n '8p' "$selected")
        rebuild=no
        bios_raid=no
        if [ "$sel_kind" = bios-raid-imsm ]; then
            case "$blocked" in ''|'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') bios_raid=yes;; esac
            bios_members=$(sed -n '9p' "$selected")
            if [ "$bios_raid" != yes ] || [ "$(sed -n '6p' "$selected")" != internal ] || [ -z "$bios_members" ]; then
                printf 'This disk cannot be selected: %s\n' "${blocked:-Unavailable BIOS RAID volume}" >&9
                continue
            fi
            serial=$(sed -n '2p' "$selected")
            break
        fi
        case "$blocked" in 'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') rebuild=yes;; esac
        if { [ -n "$blocked" ] && [ "$rebuild" != yes ]; } || [ "$(sed -n '6p' "$selected")" != internal ]; then
            printf 'This disk cannot be selected: %s\n' "$(sed -n '5p' "$selected")" >&9
            continue
        fi
        serial=$(sed -n '2p' "$selected")
        break
    done
    [ -n "$serial" ] || fail 'No usable disk selected after 3 attempts'
    if [ "$bios_raid" = yes ]; then
        vc_preview "$(sed -n '7p' "$selected")" "$filesystem" "$firmware" BIOS-RAID-IMSM >&9 || fail 'Cannot fit the partition layout'
        printf '\nSelected BIOS RAID volume: /dev/%s  %s GiB  %s  SERIAL=%s\nALL DATA ON THIS BIOS RAID VOLUME WILL BE ERASED. The Intel IMSM RAID container and member metadata will be preserved.\nMembers: %s\n' "$(sed -n '1p' "$selected")" "$(sed -n '3p' "$selected")" "$(sed -n '4p' "$selected")" "$serial" "$bios_members" >&9
    else
        vc_preview "$(sed -n '7p' "$selected")" "$filesystem" "$firmware" single-disk >&9 || fail 'Cannot fit the partition layout'
        printf '\nSelected: /dev/%s  %s GiB  %s  SERIAL=%s\nALL DATA ON THIS DISK WILL BE ERASED. Other disks will not be selected for installation.\n' "$(sed -n '1p' "$selected")" "$(sed -n '3p' "$selected")" "$(sed -n '4p' "$selected")" "$serial" >&9
    fi
    if [ "$rebuild" = yes ]; then
        printf 'Old partitions, swap and LVM/RAID on this disk will be removed after membership checks. Storage spanning other disks will stop and list the affected disk; select all members for a rebuild.\n' >&9
    fi
    attempt=1
    while [ "$attempt" -le 3 ]; do
        printf 'Type yes to erase and install, or no / q to cancel. Attempt %s/3: ' "$attempt" >&9
        IFS= read -r value <&8 || fail 'Console input closed; no erase confirmation'
        value=$(printf '%s' "$value" | tr A-Z a-z)
        case "$value" in
            yes)
                confirmation="ERASE $serial"
                if [ "$bios_raid" = yes ]; then
                    confirmation="ERASE BIOSRAID $serial $bios_members"
                    members_json=$(json_string "$serial")
                    for ms in $bios_members; do
                        members_json="$members_json,$(json_string "$ms")"
                    done
                    storage_plan=$(printf ',"storage_plan":{"mode":"bios-raid-imsm","disk_serials":[%s]}' "$members_json")
                elif [ "$rebuild" = yes ]; then
                    confirmation="ERASE REBUILD $serial"
                    storage_plan=$(printf ',"storage_plan":{"mode":"single-rebuild","disk_serials":["%s"]}' "$serial")
                fi
                return;;
            no|q) fail 'Installation canceled at the console';;
        esac
        printf 'Please type yes, no or q. Empty Enter does not confirm. Nothing has been erased.\n' >&9
        attempt=$((attempt + 1))
    done
    fail 'Erase confirmation did not match after 3 attempts'
}
choose_raid() {
    raid_attempt=1
    while [ "$raid_attempt" -le 3 ]; do
        printf '\nRAID1 + LVM: enter TWO disk numbers (example: 1 2), or q: ' >&9
        IFS= read -r value <&8 || fail 'Console input closed'
        case "$value" in q|Q) fail 'Installation canceled at the console';; esac
        first_number=; second_number=; extra=
        read -r first_number second_number extra <<VC_MEMBERS
$value
VC_MEMBERS
        first_row=; second_row=; index=1
        while [ "$index" -le "$disk_count" ]; do
            [ "$first_number" != "$index" ] || first_row="$work/disks/$index"
            [ "$second_number" != "$index" ] || second_row="$work/disks/$index"
            index=$((index + 1))
        done
        raid_attempt=$((raid_attempt + 1))
        if [ -z "$first_row" ] || [ -z "$second_row" ] || [ "$first_row" = "$second_row" ] || [ -n "$extra" ]; then
            printf 'Choose two different disk numbers. Nothing has been erased.\n' >&9; continue
        fi
        raid_valid=yes
        for row in "$first_row" "$second_row"; do
            [ -z "$(sed -n '8p' "$row")" ] || raid_valid=no
            case "$(sed -n '5p' "$row")" in ''|'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') ;; *) raid_valid=no;; esac
            [ "$(sed -n '6p' "$row")" = internal ] && [ "$(sed -n '7p' "$row")" -ge 120000000000 ] || raid_valid=no
            member=$(sed -n '2p' "$row")
            case "$member" in ''|*[!A-Za-z0-9_.:/-]*) raid_valid=no;; esac
        done
        if [ "$raid_valid" != yes ]; then printf 'A selected RAID member is unavailable or too small.\n' >&9; continue; fi
        serial=$(sed -n '2p' "$first_row")
        second_serial=$(sed -n '2p' "$second_row")
        [ "$serial" != "$second_serial" ] || fail 'Duplicate member serials'
        capacity=$(sed -n '7p' "$first_row"); second_capacity=$(sed -n '7p' "$second_row")
        [ "$capacity" -le "$second_capacity" ] || capacity=$second_capacity
        vc_preview "$capacity" "$filesystem" "$firmware" RAID1-LVM >&9 || fail 'Cannot fit the partition layout'
        printf '\nALL DATA ON BOTH SELECTED DISKS WILL BE ERASED:\n%s\n%s\nRebuild RAID1 mirror + LVM; capacity approximately the smaller disk.\n' "$serial" "$second_serial" >&9
        attempt=1
        while [ "$attempt" -le 3 ]; do
            printf 'Type yes to erase BOTH selected disks and install, or no / q to cancel: ' >&9
            IFS= read -r value <&8 || fail 'Console input closed'
            value=$(printf '%s' "$value" | tr A-Z a-z)
            case "$value" in
                yes) confirmation="ERASE RAID1 $serial $second_serial"; storage_plan=$(printf ',"storage_plan":{"mode":"raid1-lvm","disk_serials":["%s","%s"]}' "$serial" "$second_serial"); return;;
                no|q) fail 'Installation canceled at the console';;
            esac
            printf 'Empty Enter does not confirm. Type yes, no or q.\n' >&9
            attempt=$((attempt + 1))
        done
        fail 'RAID erase confirmation did not match'
    done
    fail 'No valid RAID member pair selected'
}
api() {
    WGETRC="$work/wget.conf" wget --ca-certificate="$work/ca.crt" --tries=1 --timeout=45 \
        --header='Content-Type: application/json' --header='Accept: text/x-ventoy-preseed' \
        --post-file="$work/request.json" -O "$work/response" "$base/$1"
}
stage=pxe-network
base={{sh .Base}}
{{if .PXEBase6}}probe_controller() {
    wget --ca-certificate="$work/ca.crt" --tries=1 --timeout=4 --max-redirect=0 \
        -O "$work/health.json" "${1%/pxe/*}/healthz" &&
        grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' "$work/health.json"
}
if ! probe_controller "$base"; then
    base={{sh .PXEBase6}}
    probe_controller "$base" || fail 'Cannot reach the PXE controller over IPv4 or IPv6'
fi
{{end}}
mac=$(boot_mac | tr A-F a-f)
printf '%s\n' "$mac" | grep -Eq '^[0-9a-f]{2}(:[0-9a-f]{2}){5}$' || fail 'Invalid boot MAC'
grep -qx "$mac" /sys/class/net/*/address || fail 'Boot MAC does not belong to this machine'
firmware=bios; [ ! -d /sys/firmware/efi ] || firmware=uefi
stage=pxe-storage-discovery
inventory > "$work/before.json"
attempt=1
while [ "$verified_internal" -eq 0 ] && [ "$attempt" -le 3 ]; do
    printf 'Waiting for internal storage to enumerate (%s/3)...\n' "$attempt" >&2
    sleep 3
    inventory > "$work/before.json"
    attempt=$((attempt + 1))
done
if [ "$detected_internal" -eq 0 ]; then
    open_console
    fail 'No verified internal disk detected. Check firmware storage settings, the controller driver and disk connections.'
fi
cp "$work/before.json" "$work/request.json"
uptime_seconds() {
    IFS=' ' read -r seconds rest < /proc/uptime || fail 'Cannot read installer uptime'
    printf '%s\n' "${seconds%%.*}"
}
issued_at=$(uptime_seconds)
stage=pxe-controller-discovery
api discover || fail 'PXE discovery failed; check network, TLS and controller logs' "$?"
sed '/^ticket=/d' "$work/response" > "$work/discovered"
ticket=$(sed -n 's/^ticket=//p' "$work/response")
serial=$(sed -n 's/^preset_disk=//p' "$work/response")
automatic=$(sed -n 's/^automatic_disk=//p' "$work/response")
policy=$(sed -n 's/^disk_policy=//p' "$work/response")
server_has_rec=no
if grep -q '^recommended_mode=' "$work/response"; then server_has_rec=yes; fi
server_rec_mode=$(sed -n 's/^recommended_mode=//p' "$work/response")
server_rec_disks=$(sed -n 's/^recommended_disks=//p' "$work/response")
server_raid_status=$(sed -n 's/^raid_status=//p' "$work/response")
case "$policy" in single-internal|single-or-console) ;; *) fail 'Disk policy changed; boot the current entry again';; esac
printf '%s\n' "$ticket" | grep -Eq '^[0-9a-f]{48}$' || fail 'Invalid authorization ticket'
confirmation=
storage_plan=
stage=pxe-console-selection
filesystem=$(sed -n 's/^filesystem=//p' "$work/response")
filesystem=${filesystem:-ext4}
if [ -n "$serial" ]; then
    filesystem=$(sed -n 's/^preset_filesystem=//p' "$work/response")
    filesystem=${filesystem:-ext4}
else
    case "$filesystem" in ext4|xfs) ;; *) fail 'Invalid default filesystem';; esac
    open_console
    choose_filesystem
    printf 'Selected filesystem: %s\n' "$filesystem" >&9
fi
case "$filesystem" in ext4|xfs) ;; *) fail 'Invalid authorized filesystem';; esac
if [ -z "$serial" ]; then
    old_storage=no
    case "$only_blocked" in 'Existing LVM or RAID'|'Active RAID or LVM'|'Active swap') old_storage=yes;; esac
    if [ "$policy" = single-or-console ] && { [ "$internal_count" -gt 1 ] || [ "$old_storage" = yes ] || [ "$has_bios_raid" = yes ]; }; then
        [ -z "$automatic" ] || fail 'Controller and client selected different disks'
        choose_disk
    else
        if [ "$has_bios_raid" = yes ]; then
            fail 'BIOS RAID volume requires local confirmation'
        fi
        if [ "$internal_count" -eq 1 ] && [ "$only_location" = internal ] && [ -n "$only_blocked" ]; then
            fail "$only_blocked"
        fi
        [ "$internal_count" -eq 1 ] && [ "$only_location" = internal ] && [ -z "$only_blocked" ] || fail 'A single usable internal disk is required'
        [ "$automatic" = "$only_serial" ] || fail 'Controller and client selected different disks'
        serial=$automatic
        for row in "$work"/disks/*; do
            if [ "$(sed -n '2p' "$row")" = "$serial" ]; then
                vc_preview "$(sed -n '7p' "$row")" "$filesystem" "$firmware" single-disk >&9 || fail 'Cannot fit the partition layout'
            fi
        done
    fi
fi
case "$serial" in ''|*[!A-Za-z0-9_.:/-]*) fail 'No authorized target disk';; esac
[ "${#serial}" -le 120 ] || fail 'Invalid target serial'
inventory > "$work/rechecked.json"
stage=pxe-storage-recheck
cmp -s "$work/before.json" "$work/rechecked.json" || fail 'Hardware or mount state changed before authorization'
# Long console sessions may outlast the controller's 15-minute ticket.
now=$(uptime_seconds)
if [ "$((now - issued_at))" -ge 720 ]; then
    stage=pxe-ticket-refresh
    cp "$work/rechecked.json" "$work/request.json"
    api discover || fail 'PXE authorization refresh failed; check network, TLS and controller logs' "$?"
    sed '/^ticket=/d' "$work/response" > "$work/rediscovered"
    cmp -s "$work/discovered" "$work/rediscovered" || fail 'PXE authorization changed while waiting at the console; boot the entry again'
    ticket=$(sed -n 's/^ticket=//p' "$work/response")
    printf '%s\n' "$ticket" | grep -Eq '^[0-9a-f]{48}$' || fail 'Invalid refreshed authorization ticket'
fi
printf '{"ticket":"%s","disk_serial":"%s","confirmation":"%s","filesystem":"%s"%s}\n' "$ticket" "$serial" "$confirmation" "$filesystem" "$storage_plan" > "$work/request.json"
stage=pxe-controller-install
api install || fail 'PXE installation authorization failed; check the installer and controller logs' "$?"
stage=pxe-configuration
inventory > "$work/rechecked.json"
cmp -s "$work/before.json" "$work/rechecked.json" || fail 'Hardware or mount state changed while fetching configuration'
grep -q '^d-i partman-auto/disk string /dev/ventoy-center-not-authorized$' "$work/response" || fail 'Incomplete preseed response'
# Authentication supplies the native configuration. Its guard independently
# verifies the actual disk and atomically claims the job before permitting writes.
debconf-set-selections "$work/response"
guard=$(debconf-get partman/early_command)
[ -n "$guard" ] || fail 'Missing installation guard'
stage=storage-guard
sh -c "$guard"
if [ "${console_open:-}" = yes ]; then
    printf '\nChecks passed. Automatic installation is starting.\n' >&9
    switch_console 1
    exec 8<&- 9>&-
    console_open=
fi
rm -f "$work/response" "$work/wget.conf"
echo 'Ventoy Center: checks passed; automatic installation is starting.'
