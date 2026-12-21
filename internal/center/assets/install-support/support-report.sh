#!/bin/sh
# Read-only checks plus report files; never restarts getty/SSH/network services.
set -eu
export LC_ALL=C
umask 077
finalize=no
if [ "$#" -gt 0 ]; then
    if [ "$#" = 1 ] && [ "$1" = --finalize ]; then
        finalize=yes
    else
        printf 'usage: %s [--finalize]\n' "$0" >&2
        exit 2
    fi
fi
state=/var/lib/ventoy-center
mkdir -p "$state" /run/lock
exec 9>/run/lock/ventoy-install-report.lock
if [ "$finalize" = yes ]; then
    flock -w 50 9 || exit 1
else
    flock -n 9 || exit 0
fi
boot=$(cat /proc/sys/kernel/random/boot_id)
tmp=$(mktemp /run/ventoy-install-report.XXXXXX)
trap 'rm -f "$tmp"' EXIT HUP INT TERM
mode=$(cat "$state/install-mode" 2>/dev/null || printf unknown)
release=$(cat "$state/install-release" 2>/dev/null || printf unknown)
kernel=$(uname -r)
rootfs=$(findmnt -n -o FSTYPE / 2>/dev/null || printf unknown)
case "$rootfs" in overlay|squashfs|iso9660|tmpfs|unknown) exit 0;; esac
initializing=no
for unit in cloud-init.service cloud-config.service cloud-final.service; do
    status=$(systemctl show "$unit" -p ActiveState 2>/dev/null | sed -n 's/^ActiveState=//p')
    [ "$status" != activating ] || initializing=yes
done
bs_retrying=no
if [ "$finalize" = no ]; then
    bs_props=$(systemctl show ventoy-center-bootstrap.service -p ActiveState -p SubState 2>/dev/null || true)
    bs_active=$(printf '%s\n' "$bs_props" | sed -n 's/^ActiveState=//p' | head -n 1)
    bs_sub=$(printf '%s\n' "$bs_props" | sed -n 's/^SubState=//p' | head -n 1)
    case "$bs_active:$bs_sub" in
        active:*) initializing=yes ;;
        activating:auto-restart)
            if [ -f "$state/automatic-checks" ] && [ ! -f "$state/completion-confirmed" ] && [ ! -f "$state/completion-rejected" ]; then
                bs_retrying=yes
            else
                initializing=yes
            fi
            ;;
        activating:*) initializing=yes ;;
    esac
fi
# A queued cloud-final/bootstrap must also settle before the final report.
if systemctl list-jobs --no-legend --no-pager 2>/dev/null | grep -Eq 'cloud-(init|config|final)'; then initializing=yes; fi
if [ "$finalize" = no ] && [ "$bs_retrying" = no ] && systemctl list-jobs --no-legend --no-pager 2>/dev/null | grep -q 'ventoy-center-bootstrap'; then initializing=yes; fi
{
    printf '\nVentoy installation report | %s | %s\n' "$release" "$mode"
    printf 'Booted installed system: %s | kernel %s | root filesystem %s\n' "$(hostname)" "$kernel" "$rootfs"
    ip -4 -o addr show scope global 2>/dev/null | awk '{print "IPv4: " $2 " " $4}'
    ip -6 -o addr show scope global 2>/dev/null | awk '{print "IPv6: " $2 " " $4}'
    printf 'First-boot initialization: %s\n' "$initializing"
    if [ "$mode" = automatic ]; then
        if [ -f "$state/automatic-checks" ]; then
            printf 'Automatic installation checks: PASSED (SSH policy, filesystem, kernel/update policy).\n'
            if [ -f "$state/completion-confirmed" ]; then
                printf 'Center completion: CONFIRMED.\n'
            elif [ -f "$state/completion-rejected" ]; then
                printf 'Center completion: OPERATOR REVIEW. '
                cat "$state/completion-rejected"
            elif grep -Eq '^completion=(installed|enrolled)$' "$state/automatic-checks"; then
                printf 'Center completion: PENDING. Local checks have passed.\n'
            fi
            printf 'Acceptance boot: '; sed -n 's/^boot=//p' "$state/automatic-checks"
            printf 'Current boot: %s (current update policy checked separately below).\n' "$boot"
        else
            printf 'Automatic installation checks: PENDING / FAILED; inspect journalctl -u ventoy-center-bootstrap.\n'
        fi
    else
        printf 'Manual installation: accounts and network follow your installer choices.\n'
    fi
    policy=/usr/local/sbin/ventoy-center-update-policy
    if [ -f "$policy" ]; then
        if /bin/sh "$policy" --check > "$state/report-update-check.log" 2>&1; then
            printf 'Kernel lock and automatic updates: VERIFIED.\n'
        else
            printf 'Kernel lock and automatic updates: NEEDS ATTENTION (report-update-check.log).\n'
        fi
    else
        printf 'Kernel lock and automatic updates: not independently verified here; run setup.\n'
    fi
    if [ -f /proc/mdstat ] && grep -q '^md' /proc/mdstat; then
        printf 'Software RAID (initial synchronization is not an installation failure):\n'
        cat /proc/mdstat
    fi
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
        setup_cmd='sudo ventoy-linux-setup'
    else
        runner=/root/ventoy-linux-setup.run
        actual=$(sha256sum "$runner" 2>/dev/null | cut -d ' ' -f 1)
        expected=$(cut -d ' ' -f 1 "$runner.sha256" 2>/dev/null || true)
        setup_cmd='sudo /root/ventoy-linux-setup.run'
    fi
    if [ -f "$state/manual-init/status" ]; then
        sh "$(dirname -- "$0")/support-metadata.sh" --setup-fields "$state/manual-init" "$actual" | sed -n \
            -e 's/^setup=/Setup result: /p' -e 's/^setup_applied_sha256=\(.\{1,\}\)$/Last applied runner SHA-256: \1/p' \
            -e 's/^setup_applied_payload_sha256=\(.\{1,\}\)$/Last applied payload SHA-256: \1/p'
    else
        printf 'Setup: PRELOADED, NOT EXECUTED. Run %s to configure hostname, passwords, SSH, DHCP and software.\n' "$setup_cmd"
    fi
    if [ -n "$actual" ]; then printf 'Preloaded setup SHA-256: %s\n' "$actual"; fi
    if [ -n "$expected" ]; then
        printf 'Expected setup SHA-256: %s\n' "$expected"
    fi
    printf 'Console login: enter your system username. If boot logs covered the login prompt, press Enter.\n'
    printf 'Full report: /run/ventoy-install-report.txt\n\n'
} > "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" /run/ventoy-install-report.txt
cp /run/ventoy-install-report.txt "$state/installation-report.txt"
chmod 0600 "$state/installation-report.txt"
# Keep reports available on disk and in the center without modifying login
# banners, redrawing getty or writing into an operator's console.
# Upload changed results after setup too. Keep the timer when an upload fails
# so an early DHCP race cannot silently lose the first-boot result.
uploaded=yes
if [ "$initializing" = no ]; then
    if [ -s "$state/installation-failure.log" ]; then
        digest=$(sha256sum "$state/installation-failure.log" | cut -d ' ' -f 1)
        if [ "$(cat "$state/installation-failure-uploaded" 2>/dev/null || true)" != "$digest" ]; then
            if /bin/sh /usr/local/lib/ventoy-install-support/support-diagnostic.sh resend failure >/dev/null 2>&1; then
                printf '%s\n' "$digest" > "$state/installation-failure-uploaded"
            else uploaded=no; fi
        fi
    fi
    digest=$(sha256sum /run/ventoy-install-report.txt | cut -d ' ' -f 1)
    if [ "$(cat /run/ventoy-install-report-uploaded 2>/dev/null || true)" != "$digest" ]; then
        if /bin/sh /usr/local/lib/ventoy-install-support/support-diagnostic.sh result 'Installed system boot report' >/dev/null 2>&1; then
            printf '%s\n' "$digest" > /run/ventoy-install-report-uploaded
        else uploaded=no; fi
    fi
fi
# An explicit setup check may run after a previous upload stopped the timer.
if [ "$initializing" = no ] && [ "$uploaded" = yes ]; then
    systemctl stop ventoy-install-report.timer || true
else
    systemctl start --no-block ventoy-install-report.timer
fi
