#!/bin/sh
# Machine-readable observation. Never trust it as an operator's acceptance.
set -u
state=/var/lib/ventoy-center
setup_fields() (
    init=$1
    current=$2
    result=$(head -n 1 "$init/status" 2>/dev/null || echo PRELOADED_ONLY)
    applied=
    payload=
    case "$result" in
        verified|'verified '*)
            receipt_digest() {
                printf '%s\n' "$result" | awk -v key="$1=" '{
                    for (i=2; i<=NF; i++) if (index($i,key)==1) { n++; v=substr($i,length(key)+1) }
                    if (n==1 && length(v)==64 && v !~ /[^0-9a-f]/) print v
                }'
            }
            applied=$(receipt_digest runner_sha256)
            payload=$(receipt_digest payload_sha256)
            # Older runners could mark a standalone system check verified
            # while the account or software transaction was still pending.
            if [ -e "$init/root-password-pending" ]; then
                result='pending root password request'
            elif [ -f "$init/software-request" ] && [ "$(cat "$init/software-request")" != 0 ]; then
                result='pending software request'
            elif [ -z "$applied" ] || [ -z "$payload" ]; then
                result='unverified applied setup identity'
            elif [ "$applied" != "$current" ]; then
                result='preloaded runner differs from the last verified application'
            else
                result=verified
            fi;;
    esac
    printf 'setup=%s\nsetup_applied_sha256=%s\nsetup_applied_payload_sha256=%s\n' "$result" "$applied" "$payload"
)
if [ "${1:-}" = --setup-fields ]; then setup_fields "${2:?manual-init directory required}" "${3-}"; exit; fi
emit() { printf 'VC_META %s=%s\n' "$1" "$2"; }
emit node_id "$(cat /etc/machine-id 2>/dev/null || true)"
emit attempt_id "$(cat "$state/install-attempt" 2>/dev/null || cat /proc/sys/kernel/random/boot_id)"
emit boot_id "$(cat /proc/sys/kernel/random/boot_id)"
emit hostname "$(hostname)"
emit system "$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null | tr -d '\"')"
emit mode "$(cat "$state/install-mode" 2>/dev/null || echo unknown)"
emit release "$(cat "$state/install-release" 2>/dev/null || echo unknown)"
emit cpu_vendor "$(sed -n 's/^vendor_id[[:space:]]*: //p' /proc/cpuinfo | head -n 1)"
emit rootfs "$(findmnt -n -o FSTYPE / 2>/dev/null || true)"
emit raid "$(if grep -q '^md' /proc/mdstat; then echo present; else echo absent; fi)"
if [ -f /usr/bin/ventoy-linux-setup ]; then
    runner=/usr/bin/ventoy-linux-setup
    actual=$(sha256sum "$runner" 2>/dev/null | cut -d ' ' -f 1)
    expected=$(cut -d ' ' -f 1 "$state/setup-cli.sha256" 2>/dev/null || true)
    if [ -z "$expected" ]; then
        expected=$(sed -n 's/^cli_sha256=//p' "$state/manual-setup-preloaded" 2>/dev/null | head -n 1)
    fi
    if [ -z "$expected" ] && command -v rpm >/dev/null 2>&1; then
        expected=$(rpm -q --qf '[%{FILENAMES} %{FILEDIGESTS}\n]' ventoy-linux-setup 2>/dev/null | awk '$1=="/usr/bin/ventoy-linux-setup" && length($2)==64 {print $2; exit}')
    fi
else
    runner=/root/ventoy-linux-setup.run
    actual=$(sha256sum "$runner" 2>/dev/null | cut -d ' ' -f 1)
    expected=$(cut -d ' ' -f 1 "$runner.sha256" 2>/dev/null || true)
fi
emit setup_sha256 "$actual"
emit setup_expected_sha256 "$expected"
setup_fields "$state/manual-init" "$actual" | sed 's/^setup=/setup_status=/;s/^/VC_META /'
