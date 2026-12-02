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
event() { request -H 'Content-Type: application/json' --data "{\"state\":\"$1\"}" {{sh (printf "%s/event" .Base)}}; }
finish_completion() {
    local completion_state=$1 attempt
    for attempt in 1 2 3; do
        if [ -f "$state/completion-confirmed" ] || vc_request_deadline=15 vc_request_attempts=1 event "$completion_state" >/dev/null; then
            printf '%s\n' "$completion_state" > "$state/completion-confirmed.next"
            mv -f "$state/completion-confirmed.next" "$state/completion-confirmed"
            if [ -f /usr/local/lib/ventoy-install-support/support-report.sh ]; then
                /bin/sh /usr/local/lib/ventoy-install-support/support-report.sh || true
            fi
            systemctl disable ventoy-center-bootstrap.service
            rm -f -- "$work/connection.json" "$work/node.rpm" "$work/node.deb" "$work/ca.crt"
            rm -f -- /usr/local/sbin/ventoy-center-bootstrap
            return 0
        fi
        [ "$attempt" = 3 ] || sleep 5
    done
    printf 'Ventoy local checks passed; center completion is pending. The next boot will retry.\n' >&2
    return 0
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
    exit "$rc"
}
trap 'report_first_boot_failure "$?"' ERR
stage=hostname
[ "$(hostname | tr '[:lower:]' '[:upper:]')" = {{sh .Machine.Name}} ]
stage=os-version
{{.VersionCheck}}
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
