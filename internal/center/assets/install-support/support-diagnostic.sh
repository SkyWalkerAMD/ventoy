#!/bin/sh
# Only named logs are collected. Credentials/configuration files are excluded.
set -u
export LC_ALL=C
umask 077
src=$(CDPATH= cd -- "${0%/*}" && pwd)
kind=${1:-failure}
resend=no
if [ "$kind" = resend ]; then
    kind=${2:-}
    case "$kind" in failure|observed) resend=yes;; *) exit 2;; esac
fi
case "$kind" in failure|observed|result) ;; *) exit 2;; esac
stage=${3:-}
status=${4:-}
case "$stage" in *[!a-z0-9-]*) stage=;; esac
case "$status" in *[!0-9]*) status=;; esac
tmp=$(mktemp -d /tmp/ventoy-diagnostic.XXXXXX) || exit 1
trap 'rm -rf -- "$tmp"' EXIT HUP INT TERM
redact() {
    # Older installation media use BusyBox sed without the I modifier.
    sed -E '/[Aa][Uu][Tt][Hh][Oo][Rr][Ii][Zz][Aa][Tt][Ii][Oo][Nn]|[Bb][Ee][Aa][Rr][Ee][Rr] |[Pp][Aa][Ss][Ss]([Ww][Oo][Rr][Dd]|[Ww][Dd])|[Tt][Oo][Kk][Ee][Nn]|[Ss][Ee][Cc][Rr][Ee][Tt]|--key|ssh-(rsa|ed25519)|[Pp][Rr][Ii][Vv][Aa][Tt][Ee].[Kk][Ee][Yy]|\$[1256y]\$/c\[credential-bearing line redacted]' |
        sed -E '/[A-Za-z0-9+\/=_-]{160}/c\[encoded content redacted]'
}
save_report() {
    destination=$1
    pending=$(mktemp "$destination.XXXXXX") || return 1
    if cp "$tmp/report" "$pending" && mv -f "$pending" "$destination"; then return 0; fi
    rm -f -- "$pending"
    return 1
}
if [ "$resend" = yes ]; then
    case "$kind" in
        failure) saved=/var/lib/ventoy-center/installation-failure.log;;
        observed) saved=/tmp/ventoy-install-observed.log;;
    esac
    [ -s "$saved" ] && cp "$saved" "$tmp/report" || exit 1
else
{
    [ ! -f "$src/support-metadata.sh" ] || sh "$src/support-metadata.sh"
    printf 'Ventoy release: '; cat "$src/support-version" 2>/dev/null
    printf 'Kind: %s\nReason: %s\n' "$kind" "${2:-Installer failure detected; see log excerpts}"
    [ -z "$stage" ] || printf 'VC_META failure_stage=%s\n' "$stage"
    [ -z "$status" ] || printf 'VC_META exit_status=%s\n' "$status"
    date -u; uname -r
    for mac in /sys/class/net/*/address; do printf 'MAC: '; cat "$mac"; done
    if [ "$kind" = result ]; then
        cat /run/ventoy-install-report.txt 2>/dev/null
    else
        case "$stage" in
            first-boot-*)
                printf '\n--- first-boot service journal ---\n'
                journalctl -b -u ventoy-center-bootstrap.service --no-pager -n 45 -o short-monotonic 2>/dev/null | redact | tail -c 4500
                ;;
        esac
        for log in /tmp/ventoy-center-pre.log /tmp/ventoy-center-guard.log /var/log/ventoy-center-guard.log /tmp/ventoy-center-menu.log /var/log/ventoy-center-menu.log /tmp/ventoy-center-setup-preload.log /root/ventoy-center-post.log /tmp/storage.log /tmp/anaconda.log /tmp/program.log /var/log/installer/curtin-install.log /var/log/installer/subiquity-server-debug.log /var/log/syslog /var/log/ventoy-manual-init.log; do
            [ -f "$log" ] || continue
            printf '\n--- %s ---\nFirst matching errors:\n' "$log"
            grep -im 5 -E 'error|failed|fatal|traceback|timed? ?out|exception|denied' "$log" | redact | head -c 1250
            printf '\nRecent output:\n'
            tail -n 60 "$log" | redact | tail -c 2450
        done
        printf '\n--- block devices ---\n'
        lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT 2>/dev/null || true
        cat /proc/mdstat 2>/dev/null || true
    fi
} > "$tmp/raw"
# Defense in depth: drop command/config lines with secrets and encoded blobs.
# The receiving server redacts again, including its known task credentials.
redact < "$tmp/raw" | head -c 60000 > "$tmp/report"
if [ "$kind" != result ]; then
    log_path=/tmp/ventoy-install-diagnostic.log
    if [ "$kind" = observed ]; then log_path=/tmp/ventoy-install-observed.log; fi
    if [ "$kind" = failure ] && [ "$src" = /usr/local/lib/ventoy-install-support ]; then
        log_path=/var/lib/ventoy-center/installation-failure.log
    fi
    if ! save_report "$log_path" && [ "$log_path" = /var/lib/ventoy-center/installation-failure.log ]; then
        log_path=/tmp/ventoy-install-diagnostic.log
        save_report "$log_path" || printf 'Ventoy diagnostic could not be saved locally.\n' >&2
    fi
    printf '\nVentoy diagnostic path: %s\n' "$log_path"
    printf 'Use Ctrl+Alt+F2 for a shell. No automatic erase/retry will be performed.\n'
    if [ "$kind" = failure ]; then
        {
            printf '\nINSTALLER FAILURE - original log excerpts\n'
            sed -n '/^Kind: /p; /^Reason: /p; /^VC_META failure_stage=/p; /^VC_META exit_status=/p' "$tmp/report" | head -n 4
            grep -iE -B 1 -A 2 'error|failed|timeout|existing.*(lvm|raid)|stopped|exception' "$tmp/report" | head -n 30
            printf '\nFull log: %s (Ctrl+Alt+F2)\n' "$log_path"
        } > "$tmp/summary"
        cat "$tmp/summary" >&2
        [ ! -c /dev/tty9 ] || cat "$tmp/summary" > /dev/tty9
    fi
fi
fi
[ -s "$src/support-url" ] || exit 0
url=$(cat "$src/support-url")
case "$url" in https://*/diagnostics/v1/report) ;; *) exit 0;; esac
support_curl() {
    [ ! -s "$src/support-ca.crt" ] || set -- --cacert "$src/support-ca.crt" "$@"
    curl "$@"
}
support_wget() {
    [ ! -s "$src/support-ca.crt" ] || set -- --ca-certificate="$src/support-ca.crt" "$@"
    wget "$@"
}
if [ -s "$src/support-url6" ]; then
    probe() {
        health="${1%/diagnostics/v1/report}/healthz"
        if command -v curl >/dev/null 2>&1; then
            support_curl --proto '=https' --silent --fail --connect-timeout 3 --max-time 5 "$health" >/dev/null 2>&1
        elif command -v wget >/dev/null 2>&1; then
            support_wget --tries=1 --timeout=4 --spider "$health" >/dev/null 2>&1
        else
            return 1
        fi
    }
    if ! probe "$url"; then
        url=$(cat "$src/support-url6")
        case "$url" in https://*/diagnostics/v1/report) ;; *) exit 1;; esac
        probe "$url" || exit 1
    fi
fi
if command -v curl >/dev/null 2>&1; then
    support_curl --config "$src/support-curl.conf" --proto '=https' \
        --silent --show-error --fail --connect-timeout 5 --max-time 15 \
        -H 'Content-Type: text/plain' -H "X-Ventoy-Report-Kind: $kind" --data-binary "@$tmp/report" "$url" > "$tmp/receipt" 2>/dev/null
elif command -v wget >/dev/null 2>&1; then
    WGETRC="$src/support-wget.conf" support_wget --tries=1 --timeout=15 \
        --header='Content-Type: text/plain' --header="X-Ventoy-Report-Kind: $kind" --post-file="$tmp/report" -O "$tmp/receipt" "$url" 2>/dev/null
else exit 1
fi
rc=$?
if [ "$rc" = 0 ]; then
    if [ "$kind" = failure ] && [ "$src" = /usr/local/lib/ventoy-install-support ]; then
        sha256sum "$tmp/report" | cut -d ' ' -f 1 > /var/lib/ventoy-center/installation-failure-uploaded
    fi
    printf 'Diagnostic report saved in Ventoy Center.\n'
fi
exit "$rc"
