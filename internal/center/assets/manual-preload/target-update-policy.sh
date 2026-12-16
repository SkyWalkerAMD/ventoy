#!/bin/sh
# Only the kernel/APT policy is applied here; never run the full setup.
set -eu
src=${0%/*}
[ "$src" != "$0" ] || src=.
src=$(CDPATH= cd -- "$src" && pwd)
target=${1:?Missing installed target}
[ "$target" != / ] && [ -f "$target/etc/os-release" ] || exit 1
target=$(readlink -f "$target")
[ "$target" != / ] || exit 1
ID=''
. "$target/etc/os-release"
case "$ID" in ubuntu|debian) ;; *) exit 0 ;; esac
for dir in usr usr/local usr/local/sbin var var/lib var/lib/ventoy-center var/lib/ventoy-center/kernel-policy; do
    [ ! -L "$target/$dir" ] || { echo 'Unsafe update-policy destination' >&2; exit 1; }
done
mkdir -p "$target/usr/local/sbin"
policy=$target/usr/local/sbin/ventoy-center-update-policy
[ ! -L "$policy" ] && [ ! -d "$policy" ] || exit 1
cp "$src/linux-update-policy.sh" "$policy"
chmod 0755 "$policy"
chroot_bin=$(command -v chroot 2>/dev/null || true)
if [ -z "$chroot_bin" ]; then
    for cand in /usr/sbin/chroot /sbin/chroot /usr/bin/chroot /bin/chroot; do
        if [ -x "$cand" ]; then
            chroot_bin=$cand
            break
        fi
    done
fi
[ -n "$chroot_bin" ] || { echo 'Ventoy update-policy: chroot binary not found' >&2; exit 1; }
(
    umask 022
    PATH=/usr/sbin:/usr/bin:/sbin:/bin
    LC_ALL=C
    export PATH LC_ALL
    exec "$chroot_bin" "$target" /bin/sh /usr/local/sbin/ventoy-center-update-policy --apply --offline
)
echo 'Ventoy: installed kernel locked and APT automatic updates disabled before first boot.'
