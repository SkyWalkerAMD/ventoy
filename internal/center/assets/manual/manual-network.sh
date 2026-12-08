#!/usr/bin/env bash
# Use the supplied conservative planner, then activate ONLY the new interfaces.
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C SYSTEMD_PAGER=cat
umask 077
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$here/safe-server-init.sh"
mode=${1:---check}
state=/var/lib/ventoy-center/manual-init/network
die() { echo "DHCP: $*" >&2; exit 1; }
global_addresses() {
    ip -o addr show "$@" scope global | awk '!/ (tentative|dadfailed|deprecated)( |$)/'
}
[[ $mode == --apply || $mode == --check ]] || exit 2
mkdir -p "$state"
exec 8>"$state/lock"
flock -n 8 || die 'Another DHCP setup/check is running.'
_si_init
_si_python_select
_si_backend
_si_ssh_devices
profile_identity() {
    local inode digest
    inode=$(stat -c %i -- "$1") && digest=$(sha256sum < "$1") || return 1
    printf '%s:%s\n' "$inode" "${digest%% *}"
}
publish_record() {
    "$SI_PYTHON" - "$1" "$2" <<'PY'
import os, sys
staged, target = sys.argv[1:]
with open(staged, 'rb') as stream:
    os.fsync(stream.fileno())
os.rename(staged, target)
directory = os.open(os.path.dirname(target), os.O_RDONLY)
try:
    os.fsync(directory)
finally:
    os.close(directory)
PY
}
_si_profile_intent() {
    local nic=$1 mac=$2 identity=$3 tmp
    # File backends hard-link this staged inode into place. NM publishes the
    # supplied UUID. Either identity survives an interruption after publication.
    if [[ $SI_BACKEND != nm ]]; then identity=$(profile_identity "$3") || return 1; fi
    tmp=$(mktemp "$state/.intent.XXXXXXXX") || return 1
    if ! printf '%s\t%s\t%s\t%s\n' "$nic" "$mac" "$SI_BACKEND" "$identity" > "$tmp" ||
       ! publish_record "$tmp" "$state/pending-$nic"; then rm -f -- "$tmp"; return 1; fi
}
recover_profiles() {
    local phase=$1 row nic mac backend expected target present tmp uuids profile_mac
    for row in "$state"/pending-*; do
        [[ -e $row ]] || continue
        IFS=$'\t' read -r nic mac backend expected < "$row" || die 'Unreadable DHCP transaction.'
        _si_nic_valid "$nic" && [[ $row == "$state/pending-$nic" && -n $expected ]] || die 'Invalid DHCP transaction.'
        if [[ $phase == check ]]; then
            echo "DHCP_CONFIGURATION_PENDING nic=$nic reason=unfinished profile publication"
            pending=1; continue
        fi
        if [[ ! -d /sys/class/net/$nic ]]; then
            echo "DHCP_CONFIGURATION_PENDING nic=$nic reason=interface missing"
            pending=1; continue
        fi
        [[ $backend == "$SI_BACKEND" && $(cat "/sys/class/net/$nic/address" 2>/dev/null) == "$mac" ]] ||
            die "Interface or backend changed during DHCP setup for $nic; review the saved transaction."
        present=0
        if [[ $backend == nm ]]; then
            uuids=$(nmcli -t -e no -f UUID connection show) || die 'Cannot inspect NetworkManager profiles.'
            if grep -Fxq -- "$expected" <<< "$uuids"; then
                profile_mac=$(_si_nm_value 802-3-ethernet.mac-address connection show uuid "$expected") || die "Cannot inspect $nic DHCP profile."
                [[ $(_si_nm_value connection.id connection show uuid "$expected") == "safe-dhcp-$nic" &&
                   $(_si_nm_value connection.interface-name connection show uuid "$expected") == "$nic" &&
                   $(_si_nm_value ipv4.method connection show uuid "$expected") == auto &&
                   ${profile_mac,,} == ${mac,,} ]] || die "The pending DHCP profile for $nic has changed."
                present=1
            fi
        else
            target=$(_si_target "$nic") || die "Unknown DHCP backend for $nic."
            if [[ -e $target || -L $target ]]; then
                [[ -f $target && ! -L $target && $(profile_identity "$target") == "$expected" ]] ||
                    die "The pending DHCP profile for $nic was replaced; review $target."
                present=1
            fi
        fi
        if ((present == 0)); then
            if [[ $phase == finish ]]; then echo "DHCP_CONFIGURATION_PENDING nic=$nic reason=profile not published"; pending=1; fi
            continue
        fi
        tmp=$(mktemp "$state/.managed.XXXXXXXX") || die 'Cannot stage DHCP inventory.'
        if [[ -f "$state/managed.tsv" ]]; then cat "$state/managed.tsv" > "$tmp" || die 'Cannot read DHCP inventory.'; fi
        printf '%s\t%s\t%s\n' "$nic" "$mac" "$backend" >> "$tmp" || die 'Cannot record DHCP profile.'
        sort -u "$tmp" -o "$tmp" && publish_record "$tmp" "$state/managed.tsv" || die 'Cannot publish DHCP inventory.'
        rm -f -- "$row" || die 'Cannot finish DHCP transaction.'
    done
}
apply_network_plan() {
    local rc=0
    set-network "$@" || rc=$?
    case "$rc" in 0) ;; 3) pending=1;; *) plan_error=$rc;; esac
}
activate() {
    local nic=$1 target temp filename uuid loaded
    case "$SI_BACKEND" in
        nm)
            uuid=$(nmcli -t -f connection.uuid connection show "safe-dhcp-$nic" | cut -d: -f2-)
            nmcli --wait 45 connection up uuid "$uuid" ifname "$nic";;
        netplan)
            # Generate in isolation. Publish only the new NIC's backend file,
            # avoiding netplan apply and a global NetworkManager reload.
            temp=$(mktemp -d /run/ventoy-netplan.XXXXXXXX) || return 1
            target=$(_si_target "$nic") || { rm -rf "$temp"; return 1; }
            if ! mkdir -p "$temp/etc/netplan" || ! cp -p "$target" "$temp/etc/netplan/"; then rm -rf "$temp"; return 1; fi
            if ! netplan generate --root-dir "$temp"; then rm -rf "$temp"; return 1; fi
            if [[ $SI_RENDERER == networkd ]]; then
                filename=10-netplan-$nic.network
                [[ -f "$temp/run/systemd/network/$filename" ]] || { rm -rf "$temp"; return 1; }
                loaded=$(networkctl --no-pager status "$nic" 2>/dev/null | sed -n 's/^[[:space:]]*Network File: //p') || loaded=
                # A saved, already loaded profile needs no global reload on
                # reruns. In particular, an unplugged secondary NIC must not
                # disturb the DHCP lease used to download setup/software.
                if cmp -s "$temp/run/systemd/network/$filename" "/run/systemd/network/$filename" &&
                   [[ $loaded == "/run/systemd/network/$filename" ]]; then
                    if [[ $(cat "/sys/class/net/$nic/carrier" 2>/dev/null || true) == 1 ]]; then
                        networkctl reconfigure "$nic" || { rm -rf "$temp"; return 1; }
                    fi
                    rm -rf "$temp"; return 0
                fi
                if ! install -d -m 0755 /run/systemd/network ||
                   ! install -m 0644 "$temp/run/systemd/network/$filename" "/run/systemd/network/$filename" ||
                   ! networkctl reload || ! networkctl reconfigure "$nic"; then rm -rf "$temp"; return 1; fi
            else
                filename=netplan-$nic.nmconnection
                [[ -f "$temp/run/NetworkManager/system-connections/$filename" ]] || { rm -rf "$temp"; return 1; }
                if ! install -d -m 0755 /run/NetworkManager/system-connections ||
                   ! install -m 0600 "$temp/run/NetworkManager/system-connections/$filename" "/run/NetworkManager/system-connections/$filename" ||
                   ! nmcli connection load "/run/NetworkManager/system-connections/$filename"; then rm -rf "$temp"; return 1; fi
                uuid=$(sed -n 's/^uuid=//p' "/run/NetworkManager/system-connections/$filename")
                # Load autoconnect now even if link negotiation/cable insertion
                # happens later; an explicit up would time out without carrier.
                if [[ $(cat "/sys/class/net/$nic/carrier" 2>/dev/null || true) == 1 ]]; then
                    if [[ -n $uuid ]]; then nmcli --wait 45 connection up uuid "$uuid" ifname "$nic" || { rm -rf "$temp"; return 1; }
                    else nmcli --wait 45 connection up "netplan-$nic" ifname "$nic" || { rm -rf "$temp"; return 1; }; fi
                fi
            fi
            rm -rf "$temp";;
        networkd) networkctl reload && networkctl reconfigure "$nic";;
        ifupdown|el-ifcfg) timeout 50 ifup "$nic";;
        *) return 1;;
    esac
}
pending=0
plan_error=0
if [[ $mode == --check ]]; then
    recover_profiles check
    for item in /sys/class/net/*; do
        nic=${item##*/}; rc=0
        _si_eligible "$nic" || rc=$?
        if ((rc == 0 || rc == 2)); then
            echo "DHCP_CONFIGURATION_PENDING nic=$nic reason=${SI_REASON:-unconfigured interface}"
            pending=1
        fi
    done
fi
if [[ $mode == --apply ]]; then
    recover_profiles start
    # Plan the whole operation before writes using the original eligibility
    # rules. Existing configurations (including inactive ones) are preserved.
    candidates=()
    for item in /sys/class/net/*; do
        nic=${item##*/}; rc=0
        _si_eligible "$nic" || rc=$?
        if ((rc == 0)); then candidates+=("$nic")
        elif ((rc == 2)); then echo "DHCP_REVIEW_REQUIRED nic=$nic reason=$SI_REASON"; pending=1; fi
    done
    if ((${#candidates[@]})); then
        # ISC dhclient provides a per-interface hook for secondary route/DNS
        # isolation. Unknown legacy clients are retained for manual review.
        if [[ $SI_BACKEND == ifupdown || $SI_BACKEND == el-ifcfg ]]; then
            has_network=0; _si_has_existing_network || has_network=$?
            if command -v dhclient >/dev/null && grep -q 'dhclient-enter-hooks.d' /sbin/dhclient-script; then
                hook=/etc/dhcp/dhclient-enter-hooks.d/ventoy-manual-secondary
                [[ ! -L $hook && ( ! -e $hook || -f $hook ) ]] || die 'Unexpected DHCP hook path.'
                mkdir -p /etc/dhcp/dhclient-enter-hooks.d
                # This hook is read only by ISC's client for the named new
                # interfaces; it leaves pre-existing interfaces untouched.
                if [[ -f $hook ]]; then
                    grep -qx '# Managed by Ventoy manual setup' "$hook" || die 'DHCP hook name already in use.'
                else
                    cat > "$hook" <<'HOOK'
# Managed by Ventoy manual setup
if grep -Fxq -- "${interface:-}" /var/lib/ventoy-center/manual-init/network/secondary 2>/dev/null; then
    unset new_routers new_domain_name_servers new_domain_name new_domain_search
    unset new_static_routes new_classless_static_routes new_rfc3442_classless_static_routes
    unset new_ms_classless_static_routes new_ntp_servers new_host_name
fi
HOOK
                    chmod 0644 "$hook"
                fi
                primary=
                if ((has_network == 1)); then
                    primary=${candidates[0]}
                    for nic in "${candidates[@]}"; do
                        [[ $(cat "/sys/class/net/$nic/carrier" 2>/dev/null || true) != 1 ]] || { primary=$nic; break; }
                    done
                elif ((has_network != 0)); then die 'Could not inspect existing network.'; fi
                for nic in "${candidates[@]}"; do
                    [[ $nic == "$primary" ]] || printf '%s\n' "$nic" >> "$state/secondary"
                done
                apply_network_plan --allow-legacy-secondary
            elif [[ $SI_BACKEND == ifupdown ]] && command -v dhcpcd >/dev/null; then
                cfg=/etc/dhcpcd.conf
                [[ -f $cfg && ! -L $cfg ]] || die 'dhcpcd.conf must be a regular file.'
                if sed '/^# BEGIN VENTOY DHCP INTERFACE$/,/^# END VENTOY DHCP INTERFACE$/d' "$cfg" | grep -Eq '^[[:space:]]*(interface|profile|ssid|include|static|allowinterfaces|denyinterfaces)[[:space:]]'; then
                    die 'Existing custom dhcpcd device policy requires review; retained.'
                fi
                [[ -e "$state/dhcpcd.conf.before" ]] || cp -p "$cfg" "$state/dhcpcd.conf.before"
                primary=
                if ((has_network == 1)); then
                    primary=${candidates[0]}
                    for nic in "${candidates[@]}"; do
                        [[ $(cat "/sys/class/net/$nic/carrier" 2>/dev/null || true) != 1 ]] || { primary=$nic; break; }
                    done
                elif ((has_network != 0)); then die 'Could not inspect existing network.'; fi
                for nic in "${candidates[@]}"; do
                    # Unmanaged blocks were rejected above. Reuse our block if a
                    # previous attempt stopped before publishing this profile.
                    if grep -Fxq "interface $nic" "$cfg"; then continue; fi
                    {
                        printf '\n# BEGIN VENTOY DHCP INTERFACE\ninterface %s\nnoipv6\n' "$nic"
                        if [[ $nic != "$primary" ]]; then
                            printf 'nogateway\nnooption routers,static_routes,classless_static_routes,ms_classless_static_routes\nnohook resolv.conf,hostname,timesyncd.conf\nmetric 20000\n'
                        fi
                        printf '# END VENTOY DHCP INTERFACE\n'
                    } >> "$cfg"
                done
                apply_network_plan --allow-legacy-secondary
            elif ((has_network == 1)); then
                primary=${candidates[0]}
                for nic in "${candidates[@]}"; do [[ $(cat "/sys/class/net/$nic/carrier" 2>/dev/null || true) != 1 ]] || { primary=$nic; break; }; done
                candidates=("$primary")
                apply_network_plan --iface "$primary"
            else
                echo 'DHCP_REVIEW_REQUIRED: legacy secondary interfaces retained to protect existing routes/DNS.'
                pending=1; candidates=()
            fi
        else
            apply_network_plan
        fi
    fi
    recover_profiles finish
    if [[ -f "$state/managed.tsv" ]]; then
        while IFS=$'\t' read -r nic mac backend; do
            [[ -d /sys/class/net/$nic && $(cat "/sys/class/net/$nic/address") == "$mac" ]] || { pending=1; continue; }
            [[ $backend == "$SI_BACKEND" ]] || die 'Network backend changed; review existing managed profiles.'
            # Existing, now working connections must not be bounced on reruns.
            [[ -z $(global_addresses dev "$nic") ]] || continue
            # A newly discovered NIC can be administratively DOWN, in which
            # case carrier cannot be read until it is brought up. Only touch
            # interfaces whose newly created profile is recorded above.
            ip link set dev "$nic" up
            sleep 1
            # networkd must load the new .network even without carrier. Saving
            # YAML alone leaves it unmanaged until a reboot/netplan apply.
            # Netplan's NM backend likewise needs its autoconnect profile loaded.
            if [[ $SI_BACKEND != netplan && $SI_BACKEND != networkd && $(cat "/sys/class/net/$nic/carrier" 2>/dev/null || true) != 1 ]]; then
                echo "DHCP_SAVED_NO_CARRIER nic=$nic"; continue
            fi
            if ! activate "$nic"; then echo "DHCP_ACTIVATION_PENDING nic=$nic"; pending=1; fi
        done < "$state/managed.tsv"
    fi
fi
# Verify persistent managed DHCP plus actual addresses separately. A saved file
# does not prove that a connected interface has a usable address.
if [[ -f "$state/managed.tsv" ]]; then
    while IFS=$'\t' read -r nic mac backend; do
        [[ -d /sys/class/net/$nic && $(cat "/sys/class/net/$nic/address") == "$mac" ]] || { pending=1; continue; }
        case "$backend" in
            nm) [[ $(nmcli -t -f ipv4.method connection show "safe-dhcp-$nic") == ipv4.method:auto ]] || die "$nic persistent DHCP changed.";;
            netplan) grep -q 'dhcp4: true' "$(_si_target "$nic")" || die "$nic persistent DHCP changed.";;
            networkd) grep -qx 'DHCP=ipv4' "$(_si_target "$nic")" || die "$nic persistent DHCP changed.";;
            ifupdown) grep -qx "iface $nic inet dhcp" "$(_si_target "$nic")" || die "$nic persistent DHCP changed.";;
            el-ifcfg) grep -qx 'BOOTPROTO=dhcp' "$(_si_target "$nic")" || die "$nic persistent DHCP changed.";;
        esac
        carrier=$(cat "/sys/class/net/$nic/carrier" 2>/dev/null || true)
        address=$(global_addresses dev "$nic")
        if [[ $mode == --apply && $carrier == 1 && -z $address ]]; then
            for ((i=0;i<15;i++)); do
                sleep 2
                address=$(global_addresses dev "$nic")
                [[ -z $address ]] || break
            done
        fi
        if [[ $carrier == 1 && -z $address ]]; then echo "DHCP_LEASE_PENDING nic=$nic"; pending=1
        elif [[ -n $address ]]; then echo "DHCP_ADDRESS_VERIFIED $address"
        else echo "DHCP_SAVED_NO_CARRIER nic=$nic"; fi
    done < "$state/managed.tsv"
fi
addresses=$(global_addresses)
if [[ -n $addresses ]]; then printf '%s\n' "$addresses"
else echo 'NETWORK_PENDING: no usable global IPv4 or IPv6 address.'; pending=1; fi
((plan_error == 0)) || exit "$plan_error"
((pending == 0)) || exit 3
echo 'NETWORK_VERIFIED: existing configured interfaces retained; new managed DHCP profiles checked.'
