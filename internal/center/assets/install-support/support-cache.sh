#!/bin/sh
# Route only known official APT mirrors through the private signed-object cache.
# No index refresh, package installation, signature bypass, or kernel changes.
set -eu
src=$(CDPATH= cd -- "${0%/*}" && pwd)
select_cache() {
    [ -s "$src/support-cache-url" ] || return 0
    primary=$(cat "$src/support-cache-url")
    [ -n "$primary" ] || return 0
    alternate=
    [ ! -s "$src/support-cache-url6" ] || alternate=$(cat "$src/support-cache-url6")
    for candidate in "$primary" "$alternate"; do
        [ -n "$candidate" ] || continue
        [ "$(printf '%s' "$candidate" | wc -l)" -eq 0 ] || return 1
        printf '%s\n' "$candidate" | grep -Eq '^http://([0-9.]+|\[[0-9a-fA-F:]+\]):[0-9]+/installer-cache$' || return 1
    done
    for candidate in "$primary" "$alternate"; do
        [ -n "$candidate" ] || continue
        if [ -n "$alternate" ]; then
            health=${candidate%/installer-cache}/healthz
            if command -v curl >/dev/null 2>&1; then
                reply=$(curl --proto '=http' --silent --fail --connect-timeout 2 --max-time 4 "$health") || continue
            elif command -v wget >/dev/null 2>&1; then
                reply=$(wget -q -T 4 -t 1 -O - "$health") || continue
            else
                continue
            fi
            [ "$reply" = ventoy-installer-cache ] || continue
        fi
        printf '%s\n' "$candidate"
        return 0
    done
    # Early initramfs may have no network yet. Keep the original sources;
    # Subiquity and the target installation hook select again once networking is up.
    return 0
}
if [ "${1:-}" = --url ]; then select_cache; exit; fi
target=${1:?target root required}
[ -d "$target/etc/apt" ] || exit 0
cache=$(select_cache)
[ -n "$cache" ] || exit 0
previous=$cache
if [ -s "$src/support-cache-url6" ]; then
    previous=$(cat "$src/support-cache-url")
    [ "$previous" != "$cache" ] || previous=$(cat "$src/support-cache-url6")
fi
# These configured literals have already passed the IP/port validation above.
previous_pattern=$(printf '%s\n' "$previous" | sed -e 's/\./\\./g' -e 's/\[/\\[/g' -e 's/]/\\]/g')
for f in "$target/etc/apt/sources.list" "$target"/etc/apt/sources.list.d/*.list "$target"/etc/apt/sources.list.d/*.sources; do
    [ -f "$f" ] || continue
    [ ! -L "$f" ] || { echo "Retained linked APT source: $f"; continue; }
    tmp=$(mktemp "${f%/*}/.ventoy-cache.XXXXXX")
    # Preserve suites, components and Signed-By fields byte-for-byte.
    sed -E \
      -e "s@$previous_pattern/(ubuntu|ubuntu-security|ubuntu-archive|debian|debian-security|debian-archive)([ /]|$)@$cache/\1\2@g" \
      -e "s@https?://archive\.ubuntu\.com/ubuntu([ /]|$)@$cache/ubuntu\1@g" \
      -e "s@https?://security\.ubuntu\.com/ubuntu([ /]|$)@$cache/ubuntu-security\1@g" \
      -e "s@https?://old-releases\.ubuntu\.com/ubuntu([ /]|$)@$cache/ubuntu-archive\1@g" \
      -e "s@https?://deb\.debian\.org/debian-security([ /]|$)@$cache/debian-security\1@g" \
      -e "s@https?://security\.debian\.org/debian-security([ /]|$)@$cache/debian-security\1@g" \
      -e "s@https?://deb\.debian\.org/debian([ /]|$)@$cache/debian\1@g" \
      -e "s@https?://archive\.debian\.org/debian([ /]|$)@$cache/debian-archive\1@g" "$f" > "$tmp"
    if ! cmp -s "$f" "$tmp"; then
        [ -e "$f.before-ventoy-cache" ] || cp -p "$f" "$f.before-ventoy-cache"
        chmod 0644 "$tmp"
        mv -f "$tmp" "$f"
    else rm -f "$tmp"; fi
done
mkdir -p "$target/etc/apt/apt.conf.d"
printf 'Acquire::Retries "10";\nAcquire::http::Timeout "1200";\nAcquire::AllowInsecureRepositories "false";\n' > "$target/etc/apt/apt.conf.d/90ventoy-installer-cache"
chmod 0644 "$target/etc/apt/apt.conf.d/90ventoy-installer-cache"
