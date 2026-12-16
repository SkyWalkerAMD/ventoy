#!/usr/bin/env bash
# Ventoy Center Linux setup CLI (packaged RPM/DEB entrypoint).
set -Eeuo pipefail
# Keep setup and child-tool diagnostics in English without changing the caller.
setup_locale_set=${LC_ALL+x}
setup_user_locale=${LC_ALL-}
export LC_ALL=C PYTHONDONTWRITEBYTECODE=1
restore_user_locale() {
    if [[ $setup_locale_set == x ]]; then export LC_ALL="$setup_user_locale"; else unset LC_ALL; fi
}
umask 077
payload=/usr/lib/ventoy-linux-setup
if [[ ${1:-} == --version ]]; then echo 'Ventoy setup @SETUP_VERSION@'; exit 0; fi
if (($# == 0)); then set -- --apply; fi
case "$1" in
    --help|-h|help)
        printf 'Ventoy Linux setup %s (packaged)\n\n' '@SETUP_VERSION@'
        cat <<'HELP'
Usage: ventoy-linux-setup --help
       sudo ventoy-linux-setup [COMMAND] [OPTIONS]

System configuration
  (no command), --apply       Configure hostname, SSH, accounts, DHCP, E610
                              when needed, kernel locks and update policy.
                              Install and verify the default software group.
                              Ask for hostname and optional root password first.
  --hostname NAME             Set a hostname during full setup.
  --keep-passwords            Keep existing account passwords during setup.
  --offline                   Skip software downloads during full setup.
  --check                     Verify the applied system configuration.

Software
  --list-software             List packages and files matched by the center.
  --software                  Install or update the default software group.
  --auto-update               Check installed center packages for upgrades only.
                              Online full setup enables daily checks.
  --check-software            Verify the last installed group and saved files.
  --install-fyhoct            Install sckoct-fyh and initialize its components.

Ubuntu and Debian login
  --restore-user-login [--login-user NAME]
                              Verify ordinary-user SSH and sudo, then disable
                              direct root SSH and console password login.
  --check-login               Verify the saved ordinary-user login policy.

Setup updates and removal
  --version                   Print the local setup version.
  --check-version             Check the version published by the center.
  --update-setup              Download and install the latest setup RPM/DEB
                              package from the center without applying changes.
  --sync-tools                Download matching tools and the latest setup
                              package into /root/ventoy-tools without installing.
  --upgrade [--hostname NAME] [--keep-passwords]
                              Update the setup package and apply the current version.
  --uninstall [--dry-run] [--login-user NAME] [--include-legacy-packages]
                              Preview and confirm removal of setup-managed
                              packages, scripts, transferred files and this package.
                              Preserve SSH and account settings. Use --dry-run
                              to inspect the plan without making changes.
  --include-legacy-packages   Include matching packages from the old software
                              report in the uninstall preview.
  --help, -h, help            Print this guide offline without root.

Examples
  sudo ventoy-linux-setup --hostname server01
  sudo ventoy-linux-setup --list-software
  sudo ventoy-linux-setup --uninstall --dry-run

Exit codes: 0 completed, 1 failed, 2 invalid input, 3 system checks pending,
            4 system configuration checked with a software failure.
HELP
        exit 0;;
esac
[[ $EUID == 0 ]] || { echo 'Run with root or sudo.' >&2; exit 1; }
[[ -d $payload && ! -L $payload && -f $payload/SHA256SUMS && ! -L $payload/SHA256SUMS ]] || {
    echo "Ventoy setup payload is missing or unsafe: $payload" >&2
    exit 1
}
upgrade_args=()
if [[ ${1:-} == --upgrade ]]; then
    shift
    while (($#)); do
        case "$1" in
            --hostname)
                (($# >= 2)) && [[ -n $2 && $2 != -* ]] || { echo '--hostname requires a name.' >&2; exit 2; }
                upgrade_args+=(--hostname "$2"); shift;;
            --keep-passwords) upgrade_args+=(--keep-passwords);;
            *) echo "Unsupported upgrade option: $1 (use --update-setup for package update only)." >&2; exit 2;;
        esac
        shift
    done
    set -- --upgrade
fi
find_python() {
    local candidate
    for candidate in python3 /usr/libexec/platform-python python2 python; do
        if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (2,7) else 1)' 2>/dev/null; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    echo 'Python >=2.7 is required for center communication. Install Python from the OS media, then rerun.' >&2
    return 1
}
hostname_before=$(uname -n)
interactive_apply=1
case "${1:-}" in --check|--resume|--auto-update|--software|--list-software|--check-software|--install-fyhoct|--restore-user-login|--check-login) interactive_apply=0;; esac
echo 'Ventoy setup @SETUP_VERSION@'
case "${1:-}" in
    --uninstall)
        export VENTOY_UNINSTALL_RUNNER=""
        export VENTOY_SETUP_PACKAGED=1
        bash "$payload/install.sh" "$@"
        exit $?;;
    --sync-tools)
        (($# == 1)) || { echo 'This action takes no additional arguments.' >&2; exit 2; }
        (cd "$payload" && sha256sum --status -c SHA256SUMS) || { echo 'Stored setup package integrity check failed.' >&2; exit 1; }
        python=$(find_python)
        "$python" "$payload/software.py" --sync-tools
        "$python" "$payload/setup-release.py" --sync-package
        echo 'SYNC_COMPLETE: tools and setup package verified. No installation performed.'
        exit 0;;
    --check-version)
        (($# == 1)) || { echo 'This action takes no additional arguments.' >&2; exit 2; }
        (cd "$payload" && sha256sum --status -c SHA256SUMS) || { echo 'Stored setup package integrity check failed.' >&2; exit 1; }
        python=$(find_python)
        "$python" "$payload/setup-release.py" --check-version-package
        exit $?;;
    --update-setup)
        (($# == 1)) || { echo 'This action takes no additional arguments.' >&2; exit 2; }
        (cd "$payload" && sha256sum --status -c SHA256SUMS) || { echo 'Stored setup package integrity check failed.' >&2; exit 1; }
        python=$(find_python)
        "$python" "$payload/setup-release.py" --update-package
        exit $?;;
    --upgrade)
        (cd "$payload" && sha256sum --status -c SHA256SUMS) || { echo 'Stored setup package integrity check failed.' >&2; exit 1; }
        python=$(find_python)
        "$python" "$payload/setup-release.py" --update-package
        echo 'SETUP_UPGRADE: applying the verified center setup package; existing configured account passwords are retained.'
        restore_user_locale
        exec /usr/bin/ventoy-linux-setup --apply ${upgrade_args[@]+"${upgrade_args[@]}"};;
esac
payload_sha256=$(sha256sum "$payload/SHA256SUMS" | cut -d' ' -f1)
cli_sha256=$(sha256sum "$0" | cut -d' ' -f1)
setup_rc=0
VENTOY_SETUP_RUNNER_IDENTITY="$payload_sha256 $cli_sha256" VENTOY_SETUP_PACKAGED=1 bash "$payload/install.sh" "$@" || setup_rc=$?
case "${1:-}" in --restore-user-login|--check-login|--install-fyhoct) exit "$setup_rc";; esac
if (((setup_rc == 0 || setup_rc == 3 || setup_rc == 4) && interactive_apply)) && [[ -t 0 && -t 1 && -t 2 ]]; then
    if hostname_after=$(uname -n) && [[ "$hostname_before" != "$hostname_after" ]]; then
        echo "HOSTNAME_VERIFIED: $hostname_after. To refresh a cached Bash prompt, run exec bash in your current shell."
    fi
fi
exit "$setup_rc"
