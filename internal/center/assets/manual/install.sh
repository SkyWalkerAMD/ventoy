#!/usr/bin/env bash
# Ventoy Center manual-install setup. Run after booting the installed OS.
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C SYSTEMD_PAGER=cat PYTHONDONTWRITEBYTECODE=1
umask 077
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
state=/var/lib/ventoy-center/manual-init
mode=--apply
case "${1:-}" in
    --apply|--resume|--check|--auto-update|--software|--list-software|--check-software|--install-fyhoct|--uninstall|--restore-user-login|--check-login|--help|-h)
        mode=$1; shift;;
esac
name=; offline=0; keep_passwords=0; login_user=; legacy=0; dry_run=0; password_fd=0
die() { echo "Manual setup: $*" >&2; exit 1; }
while (($#)); do
    case "$1" in
        --hostname) (($# >= 2)) || exit 2; name=$2; shift;;
        --offline) offline=1;;
        --keep-passwords) keep_passwords=1;;
        --root-password-fd) password_fd=1;;
        --include-legacy-packages) legacy=1;;
        --dry-run) dry_run=1;;
        --login-user) (($# >= 2)) && [[ -n $2 && $2 != -* ]] || exit 2; login_user=$2; shift;;
        *) die "Unknown argument: $1";;
    esac
    shift
done
case "$mode" in
    --apply|--resume|--check|--auto-update|--software|--list-software|--check-software|--install-fyhoct|--uninstall|--restore-user-login|--check-login) ;;
    --help|-h)
        cat <<'HELP'
sudo ventoy-linux-setup [--hostname NAME] [--offline] [--keep-passwords]
sudo ./ventoy-linux-setup.run [--hostname NAME] [--offline] [--keep-passwords]
sudo bash install.sh [--hostname NAME] [--offline] [--keep-passwords]
sudo bash /opt/ventoy-manual/current/install.sh --check
sudo bash ventoy-linux-setup.run --software
sudo bash ventoy-linux-setup.run --list-software
sudo bash ventoy-linux-setup.run --check-software
sudo bash ventoy-linux-setup.run --install-fyhoct
sudo bash ventoy-linux-setup.run --uninstall [--dry-run] [--login-user user] [--include-legacy-packages]
sudo bash ventoy-linux-setup.run --restore-user-login [--login-user user]
sudo bash ventoy-linux-setup.run --check-login

Installs E610 support when required; enables root/user SSH password login;
configures unconfigured wired NICs for DHCP and activates new profiles;
locks the installed kernel, disables automatic updates, and verifies results.
No arguments applies the full configuration and installs/verifies the matching
default software group. --apply remains a compatible alias for this default.
Root-level archives and standalone tools from the software library are copied
and verified in /root/ventoy-tools without extraction or execution.
Matching DEB/RPM packages are retained there too, including on installation failure.
Configured sckocstp/fyhocsys 0.8.6+ nodes join their pinned center after installation;
their native services start on boot. Enrollment failures keep the setup retry request.
--software installs that group alone; no account/network/hostname changes.
--install-fyhoct explicitly installs sckoct-fyh and initializes its components.
The current persistent hostname is preserved unless --hostname NAME is given.
An explicit hostname is applied once; later administrator changes are retained.
Interactive full setup asks for a hostname; Enter keeps the current name.
Boot recovery and non-interactive runs do not prompt.
Missing dependencies may be installed from this system's configured repositories.
An unattended first setup uses user / ventoy and root / ventoy.
At a terminal, Enter or timeout keeps the existing root password.
An entered root password is applied and verified during account setup.
Existing users and configured static networks are preserved. --keep-passwords
retains existing account passwords (root must already have an unlocked password).
Missing packages may be installed, but no system/kernel upgrade is performed.
--offline prohibits package downloads. E610 driver activation may need a reboot;
the installed service resumes setup and verifies it on subsequent boots.
Exit 0 = verified, 1 = failed, 2 = invalid arguments, 3 = pending/reboot required.
Exit 4 = system checks completed, but software installation/verification failed.
Optional Ubuntu/Debian action --restore-user-login verifies an existing user's
password SSH login and sudo, then disables root SSH and console password login.
It changes no passwords or software. Future setup/upgrade runs retain this choice.
New installations still allow direct root login by default. --check-login is read-only.
--uninstall previews and removes setup-owned packages and files after confirmation.
Login settings are preserved. Use --restore-user-login separately to change access.
--include-legacy-packages also offers matching packages from the old software report.
HELP
        exit 0;;
    *) exit 2;;
esac
[[ $password_fd == 0 || $mode == --resume ]] || die 'Password handoff requires resume.'
set +ax
unset new_root_password
new_root_password=
if ((password_fd)); then
    ulimit -c 0
    IFS= read -r new_root_password <&9 && [[ -n $new_root_password ]] || die 'Root password handoff was interrupted.'
    exec 9<&-
fi
if [[ -n $login_user && $mode != --restore-user-login && $mode != --uninstall ]]; then
    die '--login-user requires --restore-user-login or --uninstall.'
fi
if [[ $legacy == 1 && $mode != --uninstall ]]; then
    die '--include-legacy-packages requires --uninstall.'
fi
if [[ $dry_run == 1 && $mode != --uninstall ]]; then die "--dry-run requires --uninstall."; fi
if [[ $mode == --uninstall ]]; then
    [[ -z $name && $offline == 0 && $keep_passwords == 0 ]] || die 'Uninstall cannot be combined with full-setup options.'
fi
if [[ $mode == --restore-user-login || $mode == --check-login ]]; then
    [[ -z $name && $offline == 0 && $keep_passwords == 0 ]] || die 'Login actions cannot be combined with full-setup options.'
fi
if [[ $mode == --install-fyhoct ]]; then
    [[ -z $name && $offline == 0 && $keep_passwords == 0 ]] || die '--install-fyhoct does not accept additional options.'
fi
if [[ -n "$name" && $mode != --apply ]]; then
    echo '--hostname requires full setup; run setup --hostname NAME before software-only enrollment.' >&2
    exit 2
fi
[[ $EUID == 0 && -d /run/systemd/system ]] || die 'Run as root in the installed, booted system.'
[[ $(stat -Lc '%d:%i' /) == $(stat -Lc '%d:%i' /proc/1/root) ]] || die 'Do not run in a chroot.'
[[ ! -e /run/anaconda && ! -e /run/casper && ! -e /lib/debian-installer ]] || die 'Do not run in the live installer.'
case "$(findmnt -n -o FSTYPE /)" in overlay|aufs|squashfs|tmpfs|ramfs) die 'Live/container root is not supported.';; esac
. /etc/os-release
case "$ID" in
    ubuntu|debian) family=apt;;
    centos|rocky|almalinux|rhel|ol|scientific|anolis) family=rpm;;
    *) die "Unsupported Linux distribution: $ID";;
esac
[[ ! -L ${state%/*} && ! -L $state ]] || die 'Unsafe setup state directory.'
if [[ $dry_run == 0 ]]; then
    mkdir -p "$state"
    [[ ! -L $state/lock ]] || die "Unsafe setup lock."
    exec 7>>"$state/lock"
    flock -n 7 || die 'Another setup/check is running.'
fi
if [[ $mode == --resume && -f $state/uninstalling ]]; then
    echo 'UNINSTALL_PENDING: rerun --uninstall. Automatic setup is paused.' >&2
    exit 3
fi
case "$mode" in
    --uninstall)
        (cd "$here" && sha256sum --status -c SHA256SUMS) || die 'Package integrity check failed.'
        uninstall_args=("${VENTOY_UNINSTALL_RUNNER:-}")
        [[ -z $login_user ]] || uninstall_args+=(--login-user "$login_user")
        [[ $dry_run == 0 ]] || uninstall_args+=(--dry-run)
        [[ $legacy == 0 ]] || uninstall_args+=(--include-legacy-packages)
        for python in python3 /usr/libexec/platform-python python2 python; do
            if command -v "$python" >/dev/null && "$python" -c 'import fcntl' 2>/dev/null; then
                "$python" "$here/uninstall.py" "${uninstall_args[@]}"
                exit $?
            fi
        done
        die 'Uninstall requires Python.';;
    --restore-user-login|--check-login)
        [[ $family == apt ]] || die 'This optional login mode is only for Ubuntu and Debian.'
        (cd "$here" && sha256sum --status -c SHA256SUMS) || die 'Package integrity check failed.'
        command -v python3 >/dev/null || die 'Python 3 is required for this login action.'
        login_args=(--check)
        if [[ $mode == --restore-user-login ]]; then
            login_args=(--restore-user-login)
            [[ -z $login_user ]] || login_args+=(--login-user "$login_user")
        fi
        flock -u 7
        exec python3 "$here/login-mode.py" "${login_args[@]}";;
esac
software_action() {
    local python= candidate
    for candidate in python3 /usr/libexec/platform-python python2 python; do
        if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import ssl; ssl.create_default_context()' >/dev/null 2>&1; then
            python=$candidate; break
        fi
    done
    [[ -n $python ]] || die 'Software setup requires Python with verified TLS support (2.7.9+ or 3.x).'
    "$python" "$here/software.py" "$1"
}
case "$mode" in
    --auto-update)
        [[ $offline == 0 && ! -e $state/uninstalling && -f $state/offline &&
           $(<"$state/offline") == 0 && -f $state/software-request &&
           $(<"$state/software-request") == 0 && -f $state/applied-version ]] || exit 0
        (cd "$here" && sha256sum --status -c SHA256SUMS) || die 'Package integrity check failed.'
        software_action "$mode"
        exit $?;;
    --software|--list-software|--check-software|--install-fyhoct)
        [[ $offline == 0 || $mode == --check-software ]] || die 'Software download is disabled by --offline.'
        (cd "$here" && sha256sum --status -c SHA256SUMS) || die 'Package integrity check failed.'
        exec > >(tee -a /var/log/ventoy-software.log) 2>&1
        software_action "$mode"
        exit $?;;
esac
choose_hostname() {
    # Read only during an explicit interactive full setup. Boot recovery and
    # software-only/check modes must never wait for console input.
    if [[ -z "$name" && -t 0 && -t 1 ]]; then
        printf 'Current hostname: %s\n' "$(cat /etc/hostname)"
        echo 'Automatic node enrollment uses this hostname; choose a unique name for each machine.'
        local attempt
        for attempt in 1 2 3; do
            read -r -p 'New hostname (Enter to keep current): ' name || {
                echo 'Hostname entry canceled; setup has not been applied.' >&2; exit 2;
            }
            [[ -n "$name" ]] || return 0
            name=${name,,}
            _si_hostname_valid "$name" && return 0
            echo 'Invalid hostname. Use letters, digits, dots and hyphens; no IP address or localhost.' >&2
        done
        echo 'No valid hostname entered; setup has not been applied.' >&2
        exit 2
    fi
    [[ -n "$name" ]] || return 0
    name=${name,,}
    _si_hostname_valid "$name" || { echo 'Invalid --hostname; setup has not been applied.' >&2; exit 2; }
}
write_setup_status() {
    local path=$1
    printf '%s\n' "$2" > "$path.new" && mv -f -- "$path.new" "$path"
}
current_stage=initialization
setup_stage() { current_stage=$1; printf '\nSETUP_STAGE: %s\n' "$current_stage"; }
support_report_ready=0
status_file=$state/status
[[ $mode != --check ]] || status_file=$state/system-check-status
finish_setup() {
    local rc=$? result
    if ((rc == 3)) && [[ ! -f $status_file || $(<"$status_file") != 'pending '* ]]; then rc=1; fi
    if ((rc != 0 && rc != 3)); then
        result="failed stage=$current_stage exit=$rc time=$(date -Is)"
        write_setup_status "$status_file" "$result"
        if [[ $mode == --resume && $current_stage == 'system verification' ]]; then
            write_setup_status "$state/system-check-status" "$result"
        fi
        echo "SETUP_FAILED_STAGE: $current_stage (exit $rc)" >&2
    fi
    # A check may invalidate a previous success. Only a full resume can
    # complete a transaction, including software and account requests.
    if [[ $mode == --check && -f $state/status && $(<"$state/status") == 'verified '* ]]; then
        if [[ -f $state/root-password-pending ]]; then
            write_setup_status "$state/status" "pending root password request time=$(date -Is)"
        elif [[ -f $state/software-request && $(<"$state/software-request") != 0 ]]; then
            write_setup_status "$state/status" "pending software request time=$(date -Is)"
        elif ((rc != 0)) && { [[ "$here" -ef /opt/ventoy-manual/current ]] ||
                [[ -f $state/configuration-release && ${configuration_release:-} == "$(<"$state/configuration-release")" ]]; }; then
            write_setup_status "$state/status" "$(<"$status_file")"
        fi
    fi
    flock -u 7
    if ((support_report_ready)) && [[ -f "$here/support-report.sh" ]]; then /bin/sh "$here/support-report.sh" || true; fi
    exit "$rc"
}
if [[ $mode == --apply ]]; then
    (cd "$here" && sha256sum --status -c SHA256SUMS) || die 'Package integrity check failed.'
    # Resolve interactive inputs before installing drivers, changing accounts or downloading software.
    source "$here/safe-server-init.sh"
    choose_hostname
    root_intent=default
    if [[ $keep_passwords == 1 ]]; then
        root_intent=keep
    elif [[ -t 0 && -t 1 && -t 2 ]]; then
        ulimit -c 0
        new_root_password=$(bash "$here/root-password.sh" --prompt) || exit $?
        root_intent=keep
        [[ -z $new_root_password ]] || root_intent=change
    fi
    # An existing setup owns account policy, not the administrator's current
    # passwords. Upgrades/retries must not reset them or try stale defaults.
    if [[ -f "$state/accounts-set" && $(cat "$state/accounts-set") == user ]]; then
        keep_passwords=1
    fi
    # Keep a complete offline copy for automatic post-reboot continuation.
    current_stage='setup payload installation'
    trap finish_setup EXIT
    write_setup_status "$status_file" "running $(date -Is)"
    payload_sha256=$(sha256sum "$here/SHA256SUMS" | cut -d' ' -f1)
    runner_sha256=unknown
    if [[ -n ${VENTOY_SETUP_RUNNER_IDENTITY:-} ]]; then
        [[ $VENTOY_SETUP_RUNNER_IDENTITY =~ ^([0-9a-f]{64})\ ([0-9a-f]{64})$ &&
            ${BASH_REMATCH[1]} == "$payload_sha256" ]] || die 'Runner identity does not match the setup payload.'
        runner_sha256=${BASH_REMATCH[2]}
    fi
    unset VENTOY_SETUP_RUNNER_IDENTITY
    release=${payload_sha256:0:16}
    dest=/opt/ventoy-manual/$release
    [[ ! -L /opt/ventoy-manual && ! -L "$dest" ]] || die 'Unexpected package directory symlink.'
    if [[ "$here" != "$dest" ]]; then
        mkdir -p /opt/ventoy-manual
        if [[ ! -e "$dest" ]]; then
            tmp=$(mktemp -d /opt/ventoy-manual/.stage.XXXXXXXX)
            cp -a "$here/." "$tmp/"
            (cd "$tmp" && sha256sum --status -c SHA256SUMS) || die 'Installed package copy failed validation.'
            mv -T "$tmp" "$dest"
        fi
        cmp -s -- "$here/SHA256SUMS" "$dest/SHA256SUMS" || die 'Stored package manifest does not match the requested release.'
        (cd "$dest" && sha256sum --status -c SHA256SUMS) || die 'Stored package was modified.'
    fi
    # A boot retry may finish later. Only reuse this identity for the exact
    # manifest extracted from the runner that requested application.
    write_setup_status "$state/runner-request" "$payload_sha256 $runner_sha256"
    if [[ ${VENTOY_SETUP_PACKAGED:-0} == 1 ]]; then
        write_setup_status "$state/setup-source" "package"
        # Record expected packaged CLI digest for acceptance/report checks on
        # non-PXE or manually installed hosts only after verifying package DB integrity
        # (dpkg --verify exits 0 even on drift, signaling mismatches via non-empty stdout).
        if [[ $runner_sha256 =~ ^[0-9a-f]{64}$ && -f /usr/bin/ventoy-linux-setup && ! -L /usr/bin/ventoy-linux-setup &&
              $(sha256sum /usr/bin/ventoy-linux-setup | cut -d' ' -f1) == "$runner_sha256" &&
              ! -L /var/lib/ventoy-center/setup-cli.sha256 && ! -d /var/lib/ventoy-center/setup-cli.sha256 ]]; then
            pkg_verified=0
            if [[ $family == apt ]] && command -v dpkg >/dev/null 2>&1; then
                if verify_out=$(dpkg --verify ventoy-linux-setup 2>&1) && [[ -z $verify_out ]]; then pkg_verified=1; fi
            elif [[ $family == rpm ]] && command -v rpm >/dev/null 2>&1; then
                if verify_out=$(rpm -V ventoy-linux-setup 2>&1) && [[ -z $verify_out ]]; then pkg_verified=1; fi
            fi
            if [[ $pkg_verified == 1 ]]; then
                write_setup_status /var/lib/ventoy-center/setup-cli.sha256 "$runner_sha256  /usr/bin/ventoy-linux-setup"
            fi
        fi
    else
        write_setup_status "$state/setup-source" "runner"
    fi
    ln -sfn "$dest" /opt/ventoy-manual/current.new
    mv -Tf /opt/ventoy-manual/current.new /opt/ventoy-manual/current
    rm -f -- "$state/uninstalling"
    args=(--resume)
    case "$root_intent" in
        change)
            printf 'Operator password verification required\n' > "$state/root-password-pending"
            args+=(--root-password-fd);;
        keep)
            printf 'Retain the existing root password\n' > "$state/root-password-custom"
            rm -f -- "$state/root-password-pending";;
    esac
    # This is a one-time request, not a permanent hostname policy. Older
    # releases left hostname-request behind forever; never replay that file.
    if [[ -n "$name" ]]; then
        # Only retry this request while the original static name is still current.
        rm -f -- "$state/hostname-pending"
        { tr -d '\r' < /etc/hostname > "$state/hostname-before-request"; } 2>/dev/null || : > "$state/hostname-before-request"
        printf '%s\n' "$name" > "$state/hostname-pending"
    else
        # A new invocation choosing to keep the name cancels an unfinished
        # older request. Only --resume retries a still-pending explicit name.
        rm -f -- "$state/hostname-pending" "$state/hostname-before-request"
    fi
    printf '%s\n' "$offline" > "$state/offline"
    printf '%s\n' "$keep_passwords" > "$state/keep-passwords"
    printf '%s\n' "$((1 - offline))" > "$state/software-request"
    # Disable the vendor OSC hook at its source. Never replace local overrides.
    osc=/etc/profile.d/80-systemd-osc-context.sh
    mask=/etc/tmpfiles.d/20-systemd-osc-context.conf
    old=/etc/profile.d/90-ventoy-osc-context.sh
    if [[ ! -L ${osc%/*} && ! -L ${mask%/*} ]]; then
        if [[ -L $osc || -f /usr/lib/tmpfiles.d/20-systemd-osc-context.conf || -f /lib/tmpfiles.d/20-systemd-osc-context.conf ]]; then
            if [[ ! -e $mask && ! -L $mask ]]; then
                [[ -d ${mask%/*} ]] || install -d -m 0755 "${mask%/*}"
                ln -s /dev/null "$mask"
            fi
            if [[ -L $osc && $(readlink -f "$mask") == /dev/null ]]; then
                case "$(readlink -f "$osc")" in
                    /usr/lib*/systemd/profile.d/80-systemd-osc-context.sh|/lib*/systemd/profile.d/80-systemd-osc-context.sh)
                        rm -- "$osc" ;;
                esac
            fi
            if [[ -e $osc || -L $osc || $(readlink -f "$mask") != /dev/null ]]; then
                echo "OSC: existing local profile or tmpfiles override retained; inspect $osc and $mask." >&2
            fi
        fi
        if [[ ! -e $osc && ! -L $osc && -f $old && ! -L $old &&
              $(sha256sum "$old" | cut -d' ' -f1) == c6527a48abdf68922eeb77902a0787a6ece9b603ab28d9e1b453322615055601 ]]; then
            rm -- "$old"
        fi
    fi
    if [[ ${VENTOY_SETUP_PACKAGED:-0} == 1 ]]; then
        # Remove unmodified legacy .run completion drop-ins so they do not shadow
        # the packaged completion shipped in /etc/profile.d/ventoy-linux-setup-completion.sh.
        for hook in /etc/profile.d/ventoy-setup-completion.sh \
                    /usr/share/ventoy-setup/ventoy-setup-completion.bash; do
            [[ ! -L ${hook%/*} && -f $hook && ! -L $hook ]] || continue
            if cmp -s "$dest/${hook##*/}" "$hook"; then
                rm -f -- "$hook"
            fi
        done
        rmdir /usr/share/ventoy-setup 2>/dev/null || true
    else
        for hook in /usr/share/ventoy-setup/ventoy-setup-completion.bash \
                    /etc/profile.d/ventoy-setup-completion.sh; do
            [[ ! -L ${hook%/*} ]] || continue
            if [[ ! -e $hook && ! -L $hook ]]; then
                install -D -m 0644 "$dest/${hook##*/}" "$hook"
            elif [[ -L $hook ]] || ! cmp -s "$dest/${hook##*/}" "$hook"; then
                echo "Bash integration: existing $hook retained." >&2
            fi
        done
    fi
    install -m 0644 "$dest/ventoy-manual-init.service" /etc/systemd/system/ventoy-manual-init.service
    for unit in ventoy-package-update.service ventoy-package-update.timer; do
        target=/etc/systemd/system/$unit
        if [[ ! -e $target && ! -L $target ]]; then
            install -m 0644 "$dest/$unit" "$target"
        elif [[ -L $target ]] || ! cmp -s "$dest/$unit" "$target"; then
            die "Local unit override retained: $target"
        fi
    done
    if command -v restorecon >/dev/null; then
        restorecon -R /opt/ventoy-manual /etc/systemd/system/ventoy-manual-init.service /etc/systemd/system/ventoy-package-update.{service,timer}
    fi
    systemctl daemon-reload
    systemctl enable ventoy-manual-init.service
    if ((offline)); then
        systemctl stop ventoy-package-update.timer
        systemctl disable ventoy-package-update.timer
    else
        systemctl enable ventoy-package-update.timer
        systemctl start ventoy-package-update.timer
    fi
    systemctl reset-failed ventoy-manual-init.service || true
    trap - EXIT
    flock -u 7
    if [[ $root_intent == change ]]; then
        exec bash "$dest/install.sh" "${args[@]}" 9< <(printf '%s\n' "$new_root_password")
    fi
    exec bash "$dest/install.sh" "${args[@]}"
fi
trap finish_setup EXIT
write_setup_status "$status_file" "running $(date -Is)"
[[ -f "$state/offline" && -f "$state/keep-passwords" ]] || die 'Run setup without arguments (or with --apply) first.'
offline=$(cat "$state/offline"); keep_passwords=$(cat "$state/keep-passwords")
if [[ -f $state/software-request ]]; then
    case "$(<"$state/software-request")" in 0|1) ;; *) die 'Invalid software request in setup state.';; esac
fi
# Old runners can have a configured marker but no versioned migration state.
# The content digest also handles rebuilds with changed embedded policy/config.
configuration_release=$(sha256sum "$here/SHA256SUMS" | cut -d' ' -f1)
(cd "$here" && sha256sum --status -c SHA256SUMS) || die 'Stored package integrity check failed.'
support_report_ready=1
if [[ -f "$state/accounts-set" && $(cat "$state/accounts-set") == user ]]; then keep_passwords=1; fi
export VC_MANUAL_OFFLINE=$offline
exec > >(tee -a /var/log/ventoy-manual-init.log) 2>&1
printf '\n[%s] mode=%s os=%s/%s kernel=%s\n' "$(date -Is)" "$mode" "$ID" "$VERSION_ID" "$(uname -r)"
if [[ $mode == --resume ]]; then
    /bin/sh "$here/support-install.sh" /
    systemctl daemon-reload
    systemctl start ventoy-install-report.timer
fi
pending=0
if [[ $mode == --resume ]]; then
    # Older interrupted releases could leave these two private plaintext files
    # on disk. The setup lock excludes an ongoing account verification.
    for folder in "$state"/password-check.* "$state"/login-check.*; do
        [[ -d $folder && ! -L $folder && $(stat -c '%a:%u' "$folder") == 700:0 ]] || continue
        case "${folder##*/}" in password-check.*) secret_file=$folder/root-password;; *) secret_file=$folder/password;; esac
        if [[ -f $secret_file && ! -L $secret_file && $(stat -c '%a:%u' "$secret_file") == 600:0 ]]; then
            rm -f -- "$secret_file" || die 'Cannot remove an old password verification file.'
        fi
    done
fi
if [[ -e "$state/root-password-pending" || -n $new_root_password ]]; then
    setup_stage 'SSH and accounts'
    [[ -n $new_root_password && -f "$state/root-password-pending" ]] ||
        die 'Root password verification is pending. Run interactive setup to enter the password again or explicitly retain the current one.'
fi
setup_accounts() {
    if [[ -n $new_root_password ]]; then
        printf '%s\n' "$new_root_password" | bash "$here/root-password.sh" --apply "$1" "$keep_passwords" || return 1
        unset new_root_password
        new_root_password=
        rm -f -- "$state/root-password-pending"
    else
        bash "$here/manual-ssh.sh" "$1" "$keep_passwords"
    fi
}
if [[ $mode == --resume ]]; then
    # A console/SSH login can become available before Ubuntu's first-boot
    # cloud-config job finishes writing SSH and hostname settings. Join that
    # already queued job before applying our explicitly requested settings.
    # Do not start disabled cloud-init, or wait for cloud-final: the latter is
    # ordered after multi-user.target and would deadlock our resume service.
    if [[ $ID == ubuntu ]]; then
        jobs=$(systemctl list-jobs --no-legend --no-pager) || die 'Cannot inspect first-boot initialization.'
        if grep -Eq '(^|[[:space:]])cloud-config\.service([[:space:]]|$)' <<< "$jobs"; then
            echo 'Waiting for the queued Ubuntu cloud-config job before configuring the installed system.'
            timeout 180 systemctl start cloud-config.service || die 'Ubuntu cloud-config did not finish; retry setup after initialization completes.'
        fi
    fi
    # The driver step never unloads a live NIC driver or upgrades the kernel.
    setup_stage 'E610 driver preparation'
    rc=0; VENTOY_E610_RECEIPT="$state/e610-installed" bash "$here/e610-driver.sh" --apply "$here/e610" || rc=$?
    case "$rc" in 0) ;; 3) pending=1;; *) die "E610 preparation failed (exit $rc); see log.";; esac
    # The current persistent hostname belongs to the administrator. The saved
    # hostname is an observation only; setup and boot recovery must not undo a
    # later hostnamectl/safe-server-init change, even after an earlier failure.
    setup_stage 'hostname and persistence'
    name=$({ tr -d '\r' < /etc/hostname; } 2>/dev/null || true)
    explicit_hostname=0
    if [[ -f "$state/hostname-pending" ]]; then
        requested=$({ tr -d '\r' < "$state/hostname-pending"; } 2>/dev/null || true)
        if [[ -f "$state/hostname-before-request" && "$name" != "$({ tr -d '\r' < "$state/hostname-before-request"; } 2>/dev/null || true)" &&
              "${name,,}" != "${requested,,}" ]]; then
            echo 'Static hostname changed since setup was requested. Keeping the administrator change.'
            rm -f -- "$state/hostname-pending" "$state/hostname-before-request"
        else
            name=$requested
            explicit_hostname=1
        fi
    fi
    case "${name,,}" in ''|localhost|localhost.localdomain)
        name=linux-$(cut -c1-8 /etc/machine-id)
        explicit_hostname=1;;
    esac
    if ((explicit_hostname)) || [[ $({ tr -d '\r' < /etc/hostname; } 2>/dev/null || true) != "$name" ]]; then
        name=${name,,}
        bash "$here/safe-server-init.sh" hostname "$name" --update-hosts
        [[ $(hostname) == "$name" && $({ tr -d '\r' < /etc/hostname; } 2>/dev/null || true) == "$name" ]] || die 'Requested hostname was not applied; node enrollment cannot run.'
    elif [[ $(hostname) != "$name" ]]; then
        # Preserve the administrator's exact persistent hostname (including case)
        # when only the runtime name differs (for example after `hostnamectl set-hostname --static`).
        [[ -n $name && $name != *$'\n'* && ${#name} -le 64 && $name != .* && $name != *. && $name != *..* && ! $name =~ ^[0-9.]+$ ]] || die "Invalid persistent hostname in /etc/hostname: $name"
        IFS=. read -r -a _vc_labels <<< "$name"
        for _vc_label in "${_vc_labels[@]}"; do
            [[ ${#_vc_label} -le 63 && $_vc_label =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$ ]] || die "Invalid persistent hostname in /etc/hostname: $name"
        done
        hostnamectl --transient set-hostname "$name" || die "Failed to align runtime hostname with /etc/hostname: $name"
        [[ $(hostname) == "$name" && $({ tr -d '\r' < /etc/hostname; } 2>/dev/null || true) == "$name" ]] || die 'Runtime hostname could not be aligned with /etc/hostname; node enrollment cannot run.'
        printf 'Runtime hostname aligned with persistent /etc/hostname: %s\n' "$name"
    fi
    [[ $(hostname) == "$({ tr -d '\r' < /etc/hostname; } 2>/dev/null || true)" ]] || die 'Hostname verification failed.'
    printf '%s\n' "$name" > "$state/hostname"
    # Consume only after the name was applied and verified. Retire the legacy
    # sticky request as well, without using it as a source for a new name.
    rm -f -- "$state/hostname-pending" "$state/hostname-before-request" "$state/hostname-request"
    if [[ -d /etc/cloud/cloud.cfg.d ]]; then
        printf 'preserve_hostname: true\n' > /etc/cloud/cloud.cfg.d/99-ventoy-manual-hostname.cfg
    fi
    if [[ ! -e "$state/configured" || ! -f "$state/accounts-set" || $(cat "$state/accounts-set") != user ||
          ! -f "$state/configuration-release" || $(cat "$state/configuration-release") != "$configuration_release" ]]; then
        setup_stage 'new setup configuration migration'
        printf 'SETUP_MIGRATION: applying configuration from %s\n' "$(cat "$here/VERSION")"
        if ! command -v python3 >/dev/null && ! command -v python >/dev/null && [[ ! -x /usr/libexec/platform-python ]]; then
            [[ $offline == 0 ]] || die 'Python is required for safe network parsing; install it from the OS media.'
            if [[ $family == apt ]]; then
                apt_timeout=20
                [[ ! -f /etc/apt/apt.conf.d/90ventoy-installer-cache ]] || apt_timeout=1200
                apt-get -o Acquire::Retries=1 -o "Acquire::http::Timeout=$apt_timeout" update
                DEBIAN_FRONTEND=noninteractive apt-get -y --no-upgrade --no-install-recommends install python3
            else
                manager=yum; command -v dnf >/dev/null && manager=dnf
                "$manager" -y --exclude='kernel*' install python3
            fi
        fi
        # DHCP can make package installation possible on an otherwise offline host.
        setup_stage 'DHCP configuration'
        rc=0; bash "$here/manual-network.sh" --apply 7>&- || rc=$?
        case "$rc" in 0) ;; 3) pending=1;; *) die "Network setup failed (exit $rc).";; esac
        setup_stage 'SSH and accounts'
        rc=0; setup_accounts --apply || rc=$?
        if ((rc != 0)); then
            # Persist the requested update policy even if a missing SSH package
            # must wait until the E610 driver is active after reboot.
            sh "$here/linux-update-policy.sh" --apply
            die "SSH setup/check failed (exit $rc); inspect the log. Kernel/update policy was applied."
        fi
        setup_stage 'kernel lock and automatic-update policy'
        sh "$here/linux-update-policy.sh" --apply
        systemctl set-default multi-user.target
        touch "$state/configured"
    else
        if [[ -n $new_root_password ]]; then
            setup_stage 'SSH and accounts'
            setup_accounts --check || die 'Root password verification failed. Keep this session open and rerun interactive setup.'
        fi
        # A newly available E610 interface after reboot needs DHCP once.
        setup_stage 'DHCP configuration'
        rc=0; bash "$here/manual-network.sh" --apply 7>&- || rc=$?
        case "$rc" in 0) ;; 3) pending=1;; *) die "Network setup failed (exit $rc).";; esac
    fi
    setup_stage 'safe-server-init installation'
    bash "$here/safe-server-init-file.sh" --apply "$state" "$here/safe-server-init.sh" /usr/local/sbin/safe-server-init
fi
setup_stage 'system verification'
write_setup_status "$state/system-check-status" "running $(date -Is)"
[[ -f "$state/configured" ]] || die 'Initial configuration has not completed.'
[[ -s /etc/hostname && $(hostname) == "$({ tr -d '\r' < /etc/hostname; } 2>/dev/null || true)" ]] || die "Hostname verification failed (runtime=$(hostname 2>/dev/null || echo unknown), static=$({ tr -d '\r' < /etc/hostname; } 2>/dev/null || echo missing); run hostnamectl set-hostname without --static or reboot)."
sh "$here/linux-update-policy.sh" --check
bash "$here/manual-ssh.sh" --check "$keep_passwords"
rc=0; bash "$here/manual-network.sh" --check || rc=$?
case "$rc" in 0) ;; 3) pending=1;; *) die "Network verification failed (exit $rc).";; esac
rc=0; bash "$here/e610-driver.sh" --check "$here/e610" || rc=$?
case "$rc" in 0) ;; 3) pending=1;; *) die "E610 verification failed (exit $rc).";; esac
bash "$here/safe-server-init-file.sh" --check "$state" "$here/safe-server-init.sh" /usr/local/sbin/safe-server-init
[[ $(systemctl get-default) == multi-user.target ]] || die 'CLI boot target verification failed.'
if [[ $mode == --resume ]]; then
    # Record only after the new policy passed its checks. A failed migration
    # must retry even though an older release left the configured flag behind.
    printf '%s\n' "$configuration_release" > "$state/configuration-release.new"
    mv -f "$state/configuration-release.new" "$state/configuration-release"
    install -m 0600 "$here/VERSION" "$state/applied-version"
    printf 'SETUP_APPLIED_VERSION: %s (system configuration checked; software/pending status follows)\n' "$(cat "$here/VERSION")"
elif [[ ! -f "$state/configuration-release" || $(cat "$state/configuration-release") != "$configuration_release" ]]; then
    die 'This setup version has not been applied. Run full setup or --upgrade first.'
fi
system_result="verified boot=$(cat /proc/sys/kernel/random/boot_id) time=$(date -Is)"
if ((pending)); then system_result="pending $(date -Is)"; fi
write_setup_status "$state/system-check-status" "$system_result"
if [[ $mode == --resume && $offline == 0 && -f "$state/software-request" && $(cat "$state/software-request") == 1 ]]; then
    # Only a user invocation of full setup creates this request. The daily timer uses
    # a separate upgrade-only path and never replays the full installation.
    # Another interface may reach the software server while a secondary NIC
    # awaits DHCP or a driver awaits reboot. Keep pending checks independent
    # of the requested software transaction. Failures retain the retry request.
    if ((pending)); then
        echo 'SYSTEM_PENDING: continuing requested software installation using available networking.'
    fi
    # System checks above have completed. Distinguish a software failure so
    # the interactive launcher can still offer the independent password dialog
    # and refresh a changed hostname without reporting setup as successful.
    setup_stage 'software download, installation and verification'
    software_rc=0
    (software_action --software) || software_rc=$?
    if ((software_rc)); then
        echo 'SOFTWARE_FAILED: system configuration was checked, but software installation is incomplete.' >&2
        echo 'The software request is retained for retry; setup exits with status 4.' >&2
        exit 4
    fi
    printf '0\n' > "$state/software-request"
fi
if [[ $mode == --resume && $offline == 1 && -f $state/software-request && $(<"$state/software-request") == 1 ]]; then
    write_setup_status "$state/status" "pending software request (offline) time=$(date -Is)"
    echo 'PENDING: software installation was requested and still needs online setup.'
    exit 3
fi
if ((pending)); then
    echo 'PENDING: settings saved; driver reboot, firmware enrollment, or DHCP lease is still required.'
    echo 'Review the DHCP/E610 messages above. Requested software results are reported separately.'
    if [[ $mode == --resume ]]; then write_setup_status "$state/status" "$system_result"; fi
    exit 3
fi
if [[ $mode == --check ]]; then
    echo 'SYSTEM_CHECK_VERIFIED: SSH, hostname, networking, kernel lock, automatic-update disablement, and E610 status.'
else
    runner_sha256=unknown
    if [[ -f $state/runner-request ]] && read -r requested_payload requested_runner extra < "$state/runner-request" &&
            [[ $requested_payload == "$configuration_release" && $requested_runner =~ ^[0-9a-f]{64}$ && -z $extra ]]; then
        runner_sha256=$requested_runner
    fi
    write_setup_status "$state/status" "verified boot=$(cat /proc/sys/kernel/random/boot_id) time=$(date -Is) payload_sha256=$configuration_release runner_sha256=$runner_sha256"
    echo 'VERIFIED: system configuration and all requested setup steps completed.'
fi
