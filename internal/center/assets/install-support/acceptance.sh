#!/bin/sh
# Read-only acceptance snapshot. Does not install, restart, wipe or test passwords.
set -eu
export LC_ALL=C
umask 077
[ "$(id -u)" = 0 ] || { echo 'Run as root to inspect SSH and update policy.' >&2; exit 1; }
state=/var/lib/ventoy-center
mkdir -p "$state/acceptance"
boot=$(cat /proc/sys/kernel/random/boot_id)
out=$(mktemp "$state/acceptance/$boot.XXXXXX")
policy=missing
if [ -f /usr/local/sbin/ventoy-center-update-policy ]; then
    if sh /usr/local/sbin/ventoy-center-update-policy --check > "$out.policy" 2>&1; then policy=verified; else policy=failed; fi
fi
sshd_config=$(/usr/sbin/sshd -T -C user=root,host=localhost,addr=127.0.0.1 2>/dev/null || true)
ssh_active=no
for unit in ssh.service sshd.service ssh.socket; do
    if systemctl is-active --quiet "$unit"; then ssh_active=yes; fi
done
dhcp=no
if ip -4 -o addr show scope global | grep -q ' dynamic '; then dhcp=yes; fi
ipv4=no
ipv6=no
if ip -4 -o addr show scope global | grep -q .; then ipv4=yes; fi
if ip -6 -o addr show scope global | grep -q .; then ipv6=yes; fi
rootfs=$(findmnt -n -o FSTYPE /)
root_source=$(findmnt -n -o SOURCE /)
boot_source=$(findmnt -n -o SOURCE /boot 2>/dev/null || true)
mounted_block() (
    # findmnt appends a bracketed subvolume path on filesystems such as btrfs.
    source=$(readlink -f "${1%%\[*}") || exit 1
    case "$source" in /dev/*) ;; *) exit 1;; esac
    name=${source##*/}
    [ -d "/sys/class/block/$name" ] || exit 1
    printf '%s\n' "$name"
)
disk_boot=no
case "$rootfs" in
    overlay|squashfs|iso9660|tmpfs|'') ;;
    *) case "$(mounted_block "$root_source")" in
        ''|loop*|ram*|zram*|sr*) ;; *) disk_boot=yes;;
       esac;;
esac
raid=not-present
if grep -q '^md' /proc/mdstat; then
    raid=healthy-or-syncing
    if grep -Eq '\[[U_]*_[U_]*\]' /proc/mdstat; then
        raid=degraded
    elif awk '/^md[0-9]+[[:space:]]*:/ { inact = ($0 ~ /inactive/); next } inact { if ($0 !~ /super external:imsm/) { bad = 1; exit } inact = 0 } END { exit (bad || inact) ? 0 : 1 }' /proc/mdstat; then
        raid=degraded
    fi
fi
# Follow only an unambiguous chain (e.g. the root LV to its single MD PV,
# or a partition on a BIOS IMSM RAID volume to its parent MD device).
# An unrelated array elsewhere on this machine provides no mount evidence.
mounted_md() (
    name=$(mounted_block "$1") || exit 1
    node=/sys/class/block/$name
    while [ -d "$node" ]; do
        if [ -d "$node/md" ]; then printf '%s\n' "${node##*/}"; exit 0; fi
        if [ -f "$node/partition" ]; then
            real=$(readlink -f "$node") || exit 1
            parent=${real%/*}
            node=/sys/class/block/${parent##*/}
            continue
        fi
        set -- "$node"/slaves/*
        [ "$#" -eq 1 ] && [ -e "$1" ] || exit 1
        node=/sys/class/block/${1##*/}
    done
    exit 1
)
member_serials() (
    md_meta=$(cat "$1/md/metadata_version" 2>/dev/null || true)
    for member in "$1"/slaves/*; do
        [ -e "$member" ] || exit 1
        device=$(readlink -f "$member") || exit 1
        if [ -f "$device/partition" ]; then
            device=${device%/*}
        else
            case "$md_meta" in
                external:*) ;;
                *) exit 1;;
            esac
        fi
        name=${device##*/}
        case "$name" in sd*|hd*|vd*|xvd*|nvme*n*) ;; *) exit 1;; esac
        serial=$(udevadm info --query=property --path="/sys/class/block/$name" 2>/dev/null | sed -n 's/^ID_SERIAL_SHORT=//p')
        for file in "$device/device/serial" "$device/serial"; do
            if [ -z "$serial" ] && [ -r "$file" ]; then serial=$(cat "$file"); fi
        done
        if [ -z "$serial" ]; then serial=$(lsblk -dn -o SERIAL "/dev/$name" 2>/dev/null) || exit 1; fi
        serial=$(printf '%s\n' "$serial" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
        case "$serial" in ''|*[!A-Za-z0-9_.:/-]*) exit 1;; esac
        printf '%s\n' "$serial"
    done
)
mount_evidence() (
    prefix=$1
    md=$(mounted_md "$2") || exit 0
    node=/sys/class/block/$md
    serials=$(member_serials "$node") || serials=
    printf '%s_md=%s\n' "$prefix" "$md"
    for field in level raid_disks degraded; do
        printf '%s_%s=%s\n' "$prefix" "$field" "$(cat "$node/md/$field" 2>/dev/null || true)"
    done
    printf '%s_members=%s\n' "$prefix" "$(printf '%s\n' "$serials" | sort | paste -sd, -)"
)
if [ -f /usr/bin/ventoy-linux-setup ]; then
    runner=/usr/bin/ventoy-linux-setup
    actual=$(sha256sum "$runner" 2>/dev/null) || actual=
    expected=$(cut -d ' ' -f 1 "$state/setup-cli.sha256" 2>/dev/null || true)
    if [ -z "$expected" ]; then
        expected=$(sed -n 's/^cli_sha256=//p' "$state/manual-setup-preloaded" 2>/dev/null | head -n 1)
    fi
    if [ -z "$expected" ] && command -v rpm >/dev/null 2>&1; then
        expected=$(rpm -q --qf '[%{FILENAMES} %{FILEDIGESTS}\n]' ventoy-linux-setup 2>/dev/null | awk '$1=="/usr/bin/ventoy-linux-setup" && length($2)==64 {print $2; exit}')
    fi
else
    runner=/root/ventoy-linux-setup.run
    actual=$(sha256sum "$runner" 2>/dev/null) || actual=
    expected=$(cut -d ' ' -f 1 "$runner.sha256" 2>/dev/null || true)
fi
{
    printf 'format=ventoy-acceptance-v3\n'
    printf 'time=%s\nboot_id=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$boot"
    printf 'node_id=%s\nattempt_id=%s\n' "$(cat /etc/machine-id 2>/dev/null || true)" "$(cat "$state/install-attempt" 2>/dev/null || true)"
    printf 'hostname=%s\nkernel=%s\n' "$(hostname)" "$(uname -r)"
    printf 'system=%s\n' "$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release | tr -d '\"')"
    printf 'cpu_vendor=%s\n' "$(sed -n 's/^vendor_id[[:space:]]*: //p' /proc/cpuinfo | head -n 1)"
    printf 'mode=%s\nrelease=%s\n' "$(cat "$state/install-mode" 2>/dev/null || echo unknown)" "$(cat "$state/install-release" 2>/dev/null || echo unknown)"
    printf 'disk_boot=%s\nroot_source=%s\nrootfs=%s\n' "$disk_boot" "$root_source" "$rootfs"
    printf 'boot_source=%s\n' "$boot_source"
    mount_evidence root "$root_source"
    mount_evidence boot "$boot_source"
    if [ -f "$state/raid1-target-serials" ]; then
        printf 'raid1_target_members=%s\n' "$(sort "$state/raid1-target-serials" | paste -sd, -)"
    fi
    if [ -f "$state/bios-raid-target-serials" ]; then
        printf 'bios_raid_target_members=%s\n' "$(tr ' ' '\n' < "$state/bios-raid-target-serials" | grep -v '^$' | grep -v '^imsm:' | sort | paste -sd, -)"
    fi
    printf 'ssh_active=%s\n' "$ssh_active"
    printf '%s\n' "$sshd_config" | awk '$1=="permitrootlogin" || $1=="passwordauthentication" {print $1 "=" $2}'
    printf 'dhcp_observed=%s\nupdate_policy=%s\nraid=%s\n' "$dhcp" "$policy" "$raid"
    printf 'ipv4_global=%s\nipv6_global=%s\n' "$ipv4" "$ipv6"
    sh "$(dirname -- "$0")/support-metadata.sh" --setup-fields "$state/manual-init" "${actual%% *}"
    printf 'setup_sha256=%s\n' "${actual%% *}"
    printf 'setup_expected_sha256=%s\n' "$expected"
    printf '\n[storage]\n'; lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT
    printf '\n[raid]\n'; cat /proc/mdstat
    printf '\n[addresses]\n'; ip -4 -o addr show scope global; ip -6 -o addr show scope global
} > "$out"
cat "$out"
printf '\nEvidence saved: %s\n' "$out"
printf 'Also verify a real SSH login, KVM login, filesystem sizes and RAID members. This snapshot does not prove password authentication or disk-failure recovery.\n'
