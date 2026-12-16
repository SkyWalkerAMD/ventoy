#!/bin/sh
# Installer completion hook:
# - --manual (default): keep installed OS stock ISO; apply only Ubuntu/Debian
#   kernel lock & disable automatic updates (+ optional explicit ventoy.bmc).
#   Never install ventoy-linux-setup, READMEs, APT cache rewrites, or report timers.
# - --automatic: offline-install the matching native ventoy-linux-setup DEB/RPM
#   package (Policy 3A: files only), install quiet first-boot support & APT cache.
set -eu
src=${0%/*}
[ "$src" != "$0" ] || src=.
src=$(CDPATH= cd -- "$src" && pwd)
mode=manual
case "${1:-}" in
    --manual) mode=manual; shift ;;
    --automatic) mode=automatic; shift ;;
esac
target=${1:-${TARGET_MOUNT_POINT:-/target}}
[ "$target" != / ] && [ -d "$target" ] && [ -f "$target/etc/os-release" ] || {
    echo 'Ventoy preload: installed target root is missing' >&2; exit 1;
}
target=$(readlink -f "$target")
[ "$target" != / ] || exit 1

if [ "$mode" = manual ]; then
    # If an automatic installation already completed on this target, do not alter it.
    if [ -f "$target/var/lib/ventoy-center/install-mode" ] &&
       [ ! -L "$target/var/lib/ventoy-center/install-mode" ] &&
       [ "$(head -n 1 "$target/var/lib/ventoy-center/install-mode" 2>/dev/null || true)" = automatic ]; then
        /bin/sh "$src/ubuntu-reboot.sh"
        exit 0
    fi
    /bin/sh "$src/target-update-policy.sh" "$target"
    /bin/sh "$src/bmc-display-target.sh" "$target"
    /bin/sh "$src/ubuntu-reboot.sh"
    exit 0
fi

# Automatic PXE path: no symlink in the destination may redirect writes outside target.
# Note: /etc/os-release itself may legitimately be a symlink to ../usr/lib/os-release.
for dir in \
    "$target/root" "$target/etc" "$target/var" "$target/var/lib" "$target/var/lib/ventoy-center" \
    "$target/usr" "$target/usr/bin" "$target/usr/lib" "$target/usr/lib/ventoy-linux-setup" \
    "$target/dev" "$target/proc" "$target/sys"; do
    [ ! -L "$dir" ] || { echo "Ventoy preload: unsafe directory $dir" >&2; exit 1; }
done
cd "$src"
sha256sum -c setup.sha256 || exit 1
pkg_ext=
if [ -f "$src/ventoy-linux-setup.deb" ] && [ ! -f "$src/ventoy-linux-setup.rpm" ]; then
    pkg_ext=deb
elif [ -f "$src/ventoy-linux-setup.rpm" ] && [ ! -f "$src/ventoy-linux-setup.deb" ]; then
    pkg_ext=rpm
else
    echo 'Ventoy preload: expected exactly one native setup package (.deb or .rpm)' >&2
    exit 1
fi
pkg_name="ventoy-linux-setup.$pkg_ext"
digest=$(cut -d ' ' -f 1 setup.sha256)
case "$digest" in
    *[!0-9a-f]*|'') echo 'Ventoy preload: invalid setup checksum' >&2; exit 1 ;;
esac
[ "${#digest}" -eq 64 ] || { echo 'Ventoy preload: invalid setup checksum length' >&2; exit 1; }
[ "$(cat setup.sha256)" = "$digest  $pkg_name" ] || {
    echo "Ventoy preload: checksum manifest does not match $pkg_name" >&2
    exit 1
}
ID=''
. "$target/etc/os-release"
case "$ID" in
    ubuntu|debian) target_family=deb ;;
    centos|rocky|almalinux|rhel|ol|scientific|anolis) target_family=rpm ;;
    *) echo "Ventoy preload: unsupported target OS: $ID" >&2; exit 1 ;;
esac
if [ "$pkg_ext" != "$target_family" ]; then
    echo "Ventoy preload: package format $pkg_ext does not match target OS $ID ($target_family)" >&2
    exit 1
fi
mkdir -p "$target/root" "$target/var/lib/ventoy-center"
status=$target/var/lib/ventoy-center/manual-setup-preloaded
[ ! -L "$status" ] && { [ ! -e "$status" ] || [ -f "$status" ]; } || exit 1
if [ -f "$status" ] && [ "$(head -n 1 "$status")" != PRELOADED_ONLY ]; then
    echo 'Ventoy preload: existing preload marker differs; retained' >&2
    exit 1
fi
cli_receipt=$target/var/lib/ventoy-center/setup-cli.sha256
[ ! -L "$cli_receipt" ] && [ ! -d "$cli_receipt" ] || exit 1

tmp=
pkg_tmp_dir=
mounted=
is_mounted() {
    [ -r /proc/mounts ] || return 1
    while read -r _ mp _; do
        if [ "$mp" = "$1" ]; then
            return 0
        fi
    done < /proc/mounts
    return 1
}
unmount_target_fs() {
    for rel in $mounted; do
        umount "$target/$rel" >/dev/null 2>&1 || true
    done
    mounted=
}
cleanup() {
    [ -z "$tmp" ] || rm -f -- "$tmp"
    [ -z "$pkg_tmp_dir" ] || rm -rf -- "$pkg_tmp_dir"
    unmount_target_fs
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

chroot_bin=$(command -v chroot 2>/dev/null || true)
if [ -z "$chroot_bin" ]; then
    for cand in /usr/sbin/chroot /sbin/chroot /usr/bin/chroot /bin/chroot; do
        if [ -x "$cand" ]; then
            chroot_bin=$cand
            break
        fi
    done
fi
[ -n "$chroot_bin" ] || { echo 'Ventoy preload: chroot binary not found' >&2; exit 1; }

# Bind-mount virtual filesystems only when the target already has real mountpoint
# directories and the installer does not currently have them mounted (e.g. after
# Curtin / d-i in-target unmounts). Release only mounts created here.
for rel in dev proc sys; do
    if [ -d "$target/$rel" ] && ! is_mounted "$target/$rel"; then
        mount -o bind "/$rel" "$target/$rel"
        mounted="$rel $mounted"
    fi
done

# Stage package privately inside target and install offline via target's native
# package manager (no network, no extra dependencies, Policy 3A zero mutation).
# Explicitly reset umask to 022 for dpkg/rpm/setfiles so inherited installer
# umask 077 never turns /var/lib/dpkg/status or rpmdb files mode 0600.
pkg_tmp_dir=$(mktemp -d "$target/var/lib/ventoy-center/.ventoy-pkg.XXXXXX")
chmod 0700 "$pkg_tmp_dir"
cp "$src/$pkg_name" "$pkg_tmp_dir/$pkg_name"
chmod 0600 "$pkg_tmp_dir/$pkg_name"
chroot_pkg="/var/lib/ventoy-center/${pkg_tmp_dir##*/}/$pkg_name"
if [ "$pkg_ext" = deb ]; then
    (
        umask 022
        unset DEBIAN_HAS_FRONTEND DEBCONF_REDIR
        PATH=/usr/sbin:/usr/bin:/sbin:/bin
        LC_ALL=C
        DEBIAN_FRONTEND=noninteractive
        export PATH LC_ALL DEBIAN_FRONTEND
        exec "$chroot_bin" "$target" /usr/bin/dpkg --force-confold -i "$chroot_pkg"
    )
else
    (
        umask 022
        PATH=/usr/sbin:/usr/bin:/sbin:/bin
        LC_ALL=C
        export PATH LC_ALL
        exec "$chroot_bin" "$target" /usr/bin/rpm -Uvh --replacepkgs "$chroot_pkg"
    )
    if [ -x "$target/usr/sbin/setfiles" ] && [ -f "$target/etc/selinux/targeted/contexts/files/file_contexts" ]; then
        (
            umask 022
            PATH=/usr/sbin:/usr/bin:/sbin:/bin
            LC_ALL=C
            export PATH LC_ALL
            exec "$chroot_bin" "$target" /usr/sbin/setfiles -F /etc/selinux/targeted/contexts/files/file_contexts \
                /usr/bin/ventoy-linux-setup /usr/lib/ventoy-linux-setup \
                /usr/share/bash-completion/completions/ventoy-linux-setup \
                /etc/profile.d/ventoy-linux-setup-completion.sh >/dev/null 2>&1
        ) || true
    fi
fi
rm -rf -- "$pkg_tmp_dir"
pkg_tmp_dir=
unmount_target_fs

# Verify installed CLI and payload integrity directly on the target filesystem.
cli=$target/usr/bin/ventoy-linux-setup
payload_dir=$target/usr/lib/ventoy-linux-setup
[ -f "$cli" ] && [ ! -L "$cli" ] && [ -x "$cli" ] || {
    echo 'Ventoy preload: /usr/bin/ventoy-linux-setup missing after package install' >&2
    exit 1
}
[ -f "$payload_dir/SHA256SUMS" ] && [ ! -L "$payload_dir/SHA256SUMS" ] || {
    echo 'Ventoy preload: /usr/lib/ventoy-linux-setup/SHA256SUMS missing after package install' >&2
    exit 1
}
(cd "$payload_dir" && sha256sum -c SHA256SUMS >/dev/null) || {
    echo 'Ventoy preload: installed setup payload checksum verification failed' >&2
    exit 1
}
cli_sha256=$(sha256sum "$cli" | cut -d ' ' -f 1)

# Clean any unused legacy managed /root/ventoy-linux-setup.run (e.g. from a
# baked ISO); never delete an unrecognized operator-placed file.
legacy_run=$target/root/ventoy-linux-setup.run
legacy_sum=$legacy_run.sha256
if [ -f "$legacy_run" ] && [ ! -L "$legacy_run" ] && [ -f "$legacy_sum" ] && [ ! -L "$legacy_sum" ] &&
   [ -f "$status" ] && [ "$(head -n 1 "$status")" = PRELOADED_ONLY ] &&
   [ ! -e "$target/var/lib/ventoy-center/manual-init" ] && [ ! -L "$target/var/lib/ventoy-center/manual-init" ]; then
    legacy_prev=$(sha256sum "$legacy_run" | cut -d ' ' -f 1)
    if grep -Fxq "sha256=$legacy_prev" "$status" && [ "$(cat "$legacy_sum")" = "$legacy_prev  ventoy-linux-setup.run" ]; then
        rm -f -- "$legacy_run" "$legacy_sum"
    fi
fi

for name in README-ventoy-setup.txt README-ventoy-software.txt; do
    [ ! -e "$target/root/$name" ] && [ ! -L "$target/root/$name" ] || continue
    dest_sum="$target/var/lib/ventoy-center/$name.sha256"
    [ ! -L "$dest_sum" ] && [ ! -d "$dest_sum" ] || exit 1
    case "$name" in
        README-ventoy-software.txt) cp software-README.txt "$target/root/$name" ;;
        README-ventoy-setup.txt) cp README.txt "$target/root/$name" ;;
    esac
    chmod 0600 "$target/root/$name"
    tmp=$(mktemp "$target/var/lib/ventoy-center/$name.XXXXXXXX")
    (cd "$target/root" && sha256sum "$name") > "$tmp"
    chmod 0600 "$tmp"
    mv -f -- "$tmp" "$dest_sum"
    tmp=
done

tmp=$(mktemp "${cli_receipt}.XXXXXX")
printf '%s  /usr/bin/ventoy-linux-setup\n' "$cli_sha256" > "$tmp"
chmod 0600 "$tmp"
mv -f -- "$tmp" "$cli_receipt"
tmp=

tmp=$(mktemp "${status}.XXXXXX")
printf '%s\n' 'PRELOADED_ONLY' "format=$pkg_ext" "sha256=$digest" "cli_sha256=$cli_sha256" \
    'run=sudo ventoy-linux-setup' \
    'software=sudo ventoy-linux-setup --software' > "$tmp"
chmod 0600 "$tmp"
mv -f -- "$tmp" "$status"
tmp=

mode_file=$target/var/lib/ventoy-center/install-mode
[ ! -L "$mode_file" ] && [ ! -d "$mode_file" ] || exit 1
printf 'automatic\n' > "$mode_file"

/bin/sh "$src/target-update-policy.sh" "$target"
/bin/sh "$src/bmc-display-target.sh" "$target"
/bin/sh "$src/support-cache.sh" "$target"
/bin/sh "$src/support-install.sh" "$target"
echo 'Ventoy setup package preinstalled offline; run sudo ventoy-linux-setup after booting for SSH, DHCP and software.'
# Only the live installer's read-only ISO shutdown is prepared. This helper
# skips non-Casper installers and never applies the staged target setup.
/bin/sh "$src/ubuntu-reboot.sh"
