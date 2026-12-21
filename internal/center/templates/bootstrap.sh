#!/bin/bash
set -euo pipefail
umask 077
work=/var/lib/ventoy-center-bootstrap
state=/var/lib/ventoy-center
install -d -m 0700 "$work"
printf '%s' {{sh (b64 .CA)}} | base64 -d > "$work/ca.crt"
request() {
    # network-online.target can precede DHCP on hotplug interfaces (Debian 13).
    # Retry only failures before a connection exists, never HTTP authorization
    # failures or ambiguous timeouts after a one-use request might be accepted.
    local attempt=0 status=0
    while :; do
        if {{if .CA}}curl --cacert "$work/ca.crt"{{else}}curl{{end}} --fail --silent --show-error --connect-timeout 10 --max-time "${vc_request_deadline:-900}" \
            -H {{sh (printf "Authorization: Bearer %s" .Token)}} "$@"; then
            return 0
        else
            status=$?
        fi
        case "$status" in 6|7) ;; *) return "$status";; esac
        attempt=$((attempt + 1))
        [ "$attempt" -lt "${vc_request_attempts:-12}" ] || return "$status"
        sleep 5
    done
}
event() {
    local event_state=$1
    shift
    request "$@" -H 'Content-Type: application/json' --data "{\"state\":\"$event_state\"}" {{sh (printf "%s/event" .Base)}}
}
stop_completion() {
    printf '%s\n' "$1" > "$state/completion-rejected.next"
    mv -f "$state/completion-rejected.next" "$state/completion-rejected"
    printf 'Ventoy center completion requires operator review: %s.\n' "$1" >&2
    if [ -f /usr/local/lib/ventoy-install-support/support-report.sh ]; then
        /bin/sh /usr/local/lib/ventoy-install-support/support-report.sh --finalize || true
    fi
    return 1
}
finish_completion() {
    local completion_state=$1 attempt http_status checked reply transport
    local receipt_pattern='^[[:space:]]*\{[[:space:]]*"ok"[[:space:]]*:[[:space:]]*true[[:space:]]*\}[[:space:]]*$'
    if [ -f "$state/completion-rejected" ]; then
        cat "$state/completion-rejected" >&2
        return 1
    fi
    checked=$(stat -c %Y "$state/automatic-checks")
    if [ ! -f "$state/completion-confirmed" ] && [ "$(date +%s)" -ge "$((checked + 7 * 24 * 3600))" ]; then
        stop_completion 'Seven-day completion retry window elapsed'
        return 1
    fi
    for attempt in 1 2 3; do
        if [ ! -f "$state/completion-confirmed" ]; then
            transport=0
            reply=$(vc_request_deadline=15 vc_request_attempts=1 event "$completion_state" --max-filesize 4096 -w '\n%{http_code}') || transport=$?
            http_status=${reply##*$'\n'}
            if [ "$transport" = 0 ] && [ "$http_status" = 200 ] && [[ ${reply%$'\n'*} =~ $receipt_pattern ]]; then
                printf '%s\n' "$completion_state" > "$state/completion-confirmed.next"
                mv -f "$state/completion-confirmed.next" "$state/completion-confirmed"
            fi
        fi
        if [ -f "$state/completion-confirmed" ]; then
            systemctl disable ventoy-center-bootstrap.service
            rm -f -- "$work/connection.json" "$work/node.rpm" "$work/node.deb" "$work/ca.crt"
            rm -f -- /usr/local/sbin/ventoy-center-bootstrap
            if [ -f /usr/local/lib/ventoy-install-support/support-report.sh ]; then
                /bin/sh /usr/local/lib/ventoy-install-support/support-report.sh --finalize || true
            fi
            return 0
        fi
        case "$transport" in
            51|58|60|77|83|90|91) stop_completion "TLS verification failed (curl $transport)"; return 1;;
        esac
        case "$http_status" in
            408|425|429) ;;
            3??|4??) stop_completion "HTTP $http_status"; return 1;;
            200) if [ "$transport" = 0 ] || [ "$transport" = 63 ]; then stop_completion 'Invalid completion receipt'; return 1; fi;;
        esac
        [ "$attempt" = 3 ] || sleep 5
    done
    printf 'Ventoy local checks passed; the center completion will retry in five minutes.\n' >&2
    return 75
}
if [ -f "$state/automatic-checks" ]; then
    saved_completion=$(sed -n 's/^completion=//p' "$state/automatic-checks")
    case "$saved_completion" in
        installed|enrolled) finish_completion "$saved_completion"; exit 0;;
        *) exit 1;;
    esac
fi
report_first_boot_failure() {
    local rc=$1
    trap - ERR
    # Static stage names and an exit status are safe to report. Do not log
    # BASH_COMMAND, which can contain credentials.
    printf 'Ventoy first boot failed at %s (exit %s).\n' "$stage" "$rc" >&2
    if [ -f /usr/local/lib/ventoy-install-support/support-diagnostic.sh ]; then
        /bin/sh /usr/local/lib/ventoy-install-support/support-diagnostic.sh failure "First-boot step failed: $stage" "first-boot-$stage" "$rc" || true
    fi
    vc_request_deadline=15 vc_request_attempts=1 event failed >/dev/null 2>&1 || true
    # Only the saved completion receipt may trigger a systemd retry.
    if [ "$rc" = 75 ]; then exit 1; fi
    exit "$rc"
}
trap 'report_first_boot_failure "$?"' ERR
stage=hostname
[ "$(hostname | tr '[:lower:]' '[:upper:]')" = {{sh .Machine.Name}} ]
stage=os-version
(
{{.VersionCheck}}
)
stage=filesystem
{{.FilesystemCheck}}
{{if .RAIDSetup}}stage=raid
/bin/bash /usr/local/sbin/ventoy-center-raid --check
{{end}}
{{if .SSHPolicy}}# Check again after cloud-init; a locked account or overridden policy must
# not be reported as a successful root-login installation.
stage=root-ssh
/bin/sh /usr/local/sbin/ventoy-center-root-ssh --check
{{end}}
# A completed task must have the update policy in effect on first boot.
stage=update-policy
/bin/sh /usr/local/sbin/ventoy-center-update-policy --check
{{if eq .OS "ubuntu"}}stage=kernel
[ "$(uname -r)" = "$(cat /var/lib/ventoy-center/kernel-policy/expected-release)" ]
{{end}}
# A successful installer exit must also leave the requested human login account.
stage=login-account
[ "$(id -u {{sh .Request.Username}})" -ge 1000 ]
case "$(getent passwd {{sh .Request.Username}} | cut -d: -f7)" in
    ''|*/nologin|*/false|*/true) echo 'Administrator login shell unavailable' >&2; false ;;
esac
{{if .Enroll}}stage=controller-enrolling
event enrolling
stage=node-package
request {{sh (printf "%s/package" .Base)}} -o "$work/node.{{if eq .OS "ubuntu"}}deb{{else}}rpm{{end}}"
printf '%s  %s\n' {{sh .PackageSHA256}} "$work/node.{{if eq .OS "ubuntu"}}deb{{else}}rpm{{end}}" | sha256sum -c -
stage=node-configuration
request {{sh (printf "%s/connection" .Base)}} -o "$work/connection.json"
chmod 0600 "$work/connection.json"
stage=node-install
{{if eq .OS "ubuntu"}}DEBIAN_FRONTEND=noninteractive apt-get install -y "$work/node.deb"
{{else}}dnf -y install "$work/node.rpm"
{{end}}stage=node-enrollment
fyhocsys-node enroll --file "$work/connection.json"
fyhocsys-node check
systemctl is-active --quiet fyhocsys-node.service
{{end}}trap - ERR
completion_state={{if .Enroll}}enrolled{{else}}installed{{end}}
mkdir -p "$state"
printf 'boot=%s\nchecks=ssh,filesystem,kernel,update-policy,account\ncompletion=%s\n' "$(cat /proc/sys/kernel/random/boot_id)" "$completion_state" > "$state/automatic-checks.next"
mv -f "$state/automatic-checks.next" "$state/automatic-checks"
finish_completion "$completion_state"
