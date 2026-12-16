#!/bin/sh
# Installer completion hook: stage the package, never execute it.
set -eu
src=${0%/*}
[ "$src" != "$0" ] || src=.
src=$(CDPATH= cd -- "$src" && pwd)
target=${1:-${TARGET_MOUNT_POINT:-/target}}
[ "$target" != / ] && [ -d "$target" ] && [ -f "$target/etc/os-release" ] || {
    echo 'Ventoy preload: installed target root is missing' >&2; exit 1;
}
target=$(readlink -f "$target")
[ "$target" != / ] || exit 1
# No symlink in the destination may redirect a write outside the target.
for dir in "$target/root" "$target/var" "$target/var/lib" "$target/var/lib/ventoy-center"; do
    [ ! -L "$dir" ] || { echo "Ventoy preload: unsafe directory $dir" >&2; exit 1; }
done
cd "$src"
sha256sum -c setup.sha256 || exit 1
mkdir -p "$target/root" "$target/var/lib/ventoy-center"
dest=$target/root/ventoy-linux-setup.run
record=$dest.sha256
status=$target/var/lib/ventoy-center/manual-setup-preloaded
digest=$(cut -d ' ' -f 1 setup.sha256)
[ ! -L "$status" ] && { [ ! -e "$status" ] || [ -f "$status" ]; } || exit 1
[ ! -L "$record" ] && { [ ! -e "$record" ] || [ -f "$record" ]; } || exit 1
tmp=
trap '[ -z "$tmp" ] || rm -f -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
unused_preload() {
    [ -f "$status" ] && [ "$(head -n 1 "$status")" = PRELOADED_ONLY ] &&
        [ ! -e "$target/var/lib/ventoy-center/manual-init" ] &&
        [ ! -L "$target/var/lib/ventoy-center/manual-init" ]
}
backup_matches() (
    previous=$1
    case "$previous" in ''|*[!0-9a-f]*) exit 1;; esac
    [ "${#previous}" -eq 64 ] || exit 1
    backup=$dest.preload-backup.$previous
    [ ! -L "$backup" ] && [ -f "$backup" ] &&
        [ "$(sha256sum "$backup" | cut -d ' ' -f 1)" = "$previous" ]
)
if [ -e "$dest" ] || [ -L "$dest" ]; then
    [ -f "$dest" ] && [ ! -L "$dest" ] || {
        echo 'Ventoy preload: existing setup differs; retained' >&2; exit 1;
    }
    if ! cmp -s ventoy-linux-setup.run "$dest"; then
        # A baked ISO can contain an older, still inert managed preload. Only
        # replace it when both ownership records match its actual contents and
        # setup has never been applied. Preserve custom/unmarked files.
        previous=$(sha256sum "$dest" | cut -d ' ' -f 1)
        unused_preload && grep -Fxq "sha256=$previous" "$status" &&
            [ -f "$record" ] && [ "$(cat "$record")" = "$previous  ventoy-linux-setup.run" ] || {
                echo 'Ventoy preload: existing setup differs; retained' >&2; exit 1;
            }
        backup=$dest.preload-backup.$previous
        # A previous attempt may already have saved the same inode or bytes.
        if [ ! -e "$backup" ] && [ ! -L "$backup" ]; then
            ln "$dest" "$backup" || [ -f "$backup" ] || exit 1
        fi
        [ ! -L "$backup" ] && [ -f "$backup" ] && cmp -s "$dest" "$backup" || exit 1
        tmp=$(mktemp "$target/root/.ventoy-setup.XXXXXX")
        cp ventoy-linux-setup.run "$tmp"
        chmod 0700 "$tmp"
        mv -f "$tmp" "$dest"
        tmp=
        echo 'Ventoy preload: refreshed unused managed setup; previous copy retained.'
    fi
else
    tmp=$(mktemp "$target/root/.ventoy-setup.XXXXXX")
    cp ventoy-linux-setup.run "$tmp"
    chmod 0700 "$tmp"
    # Publish without overwriting an existing file, including a concurrent one.
    ln "$tmp" "$dest" || { [ ! -L "$dest" ] && [ -f "$dest" ] && cmp -s "$tmp" "$dest"; }
    rm -f "$tmp"
    tmp=
fi
[ "$(sha256sum "$dest" | cut -d ' ' -f 1)" = "$digest" ]
if [ -f "$status" ]; then
    [ "$(head -n 1 "$status")" = PRELOADED_ONLY ] || exit 1
    marked=$(sed -n 's/^sha256=//p' "$status")
    if [ "$marked" != "$digest" ]; then
        unused_preload && backup_matches "$marked" || exit 1
    fi
fi
if [ -f "$record" ] && ! cmp -s setup.sha256 "$record"; then
    # The runner was published but the old checksum was not. Only repair
    # a managed checksum backed by the matching, retained previous runner.
    old_record=$(cat "$record"); previous=${old_record%% *}
    [ "$old_record" = "$previous  ventoy-linux-setup.run" ] &&
        unused_preload && { grep -Fxq "sha256=$previous" "$status" || grep -Fxq "sha256=$digest" "$status"; } || exit 1
    backup_matches "$previous" || exit 1
fi
if [ ! -f "$record" ] || ! cmp -s setup.sha256 "$record"; then
    tmp=$(mktemp "$target/root/.ventoy-checksum.XXXXXX")
    cp setup.sha256 "$tmp"
    chmod 0600 "$tmp"
    mv -f "$tmp" "$record"
    tmp=
fi
for name in README-ventoy-setup.txt README-ventoy-software.txt; do
    [ ! -e "$target/root/$name" ] && [ ! -L "$target/root/$name" ] || continue
    case "$name" in
        README-ventoy-software.txt) cp software-README.txt "$target/root/$name" ;;
        README-ventoy-setup.txt) cp README.txt "$target/root/$name" ;;
    esac
    chmod 0600 "$target/root/$name"
    tmp=$(mktemp "$target/var/lib/ventoy-center/$name.XXXXXXXX")
    (cd "$target/root" && sha256sum "$name") > "$tmp"
    mv -fT "$tmp" "$target/var/lib/ventoy-center/$name.sha256"
    tmp=
done
tmp=$(mktemp "${status}.XXXXXX")
printf '%s\n' 'PRELOADED_ONLY' "sha256=$digest" \
    'run=sudo /root/ventoy-linux-setup.run' \
    'software=sudo /root/ventoy-linux-setup.run --software' > "$tmp"
chmod 0600 "$tmp"
mv -f "$tmp" "$status"
tmp=
/bin/sh "$src/target-update-policy.sh" "$target"
/bin/sh "$src/bmc-display-target.sh" "$target"
/bin/sh "$src/support-cache.sh" "$target"
/bin/sh "$src/support-install.sh" "$target"
echo 'Ventoy setup preloaded; run it after installation for SSH, DHCP and software.'
# Only the live installer's read-only ISO shutdown is prepared. This helper
# skips non-Casper installers and never applies the staged target setup.
/bin/sh "$src/ubuntu-reboot.sh"
