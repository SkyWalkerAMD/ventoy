#!/bin/bash
# Manage the public command while install.sh holds the manual-init lock.
set -eu
umask 077
mode=$1 state=$2 source_file=$3 target=$4
receipt=$state/safe-server-init.ownership
directory=${target%/*}
case "$mode" in --apply|--check|--remove) ;; *) exit 2;; esac
[[ ! -L $receipt && ( ! -e $receipt || -f $receipt ) ]] || { echo "Invalid ownership record: $receipt" >&2; exit 1; }
if [[ $(readlink -m -- "$directory") != "$directory" ]]; then
    echo "PRESERVED_FILE: $target (command directory is redirected)"
    if [[ $mode != --check ]]; then rm -f -- "$receipt"; fi
    [[ $mode == --remove || ( -f $target && -x $target ) ]] || exit 1
    exit 0
fi

# A byte-identical, independently installed command is still the operator's.
# Record the published inode as well as its mode and digest.
identity() {
    local digest filesystem inode_mode
    digest=$(sha256sum < "$1") || return 1
    filesystem=$(stat -f -c '%i' -- "$1") || return 1
    inode_mode=$(stat -c '%i:%a:%u:%g' -- "$1") || return 1
    printf '%s:%s %s\n' "$filesystem" "$inode_mode" "${digest%% *}"
}
record() {
    printf '%s\n' "$@" > "$receipt.new" && mv -fT -- "$receipt.new" "$receipt"
}
owned=0 current=
if [[ ! -L $target && -f $target ]]; then
    current=$(identity "$target")
    if [[ -f $receipt ]] && grep -Fxq -- "$current" "$receipt"; then owned=1; fi
fi
if [[ $mode == --remove ]]; then
    if ((owned)); then
        rm -- "$target"
    elif [[ -e $target || -L $target ]]; then
        echo "PRESERVED_FILE: $target (existing or changed outside setup)"
    fi
    rm -f -- "$receipt"
    exit 0
fi
if [[ ( -e $target || -L $target ) && $owned == 0 ]]; then
    echo "PRESERVED_FILE: $target (existing or changed outside setup)"
    if [[ $mode == --apply ]]; then rm -f -- "$receipt"; fi
    [[ -f $target && -x $target ]] || { echo "Existing command is not an executable file: $target" >&2; exit 1; }
    exit 0
fi
if [[ $mode == --check ]]; then
    ((owned)) && [[ -x $target ]] && cmp -s -- "$source_file" "$target" || {
        echo "Setup command is missing or out of date: $target" >&2; exit 1;
    }
    exit 0
fi
if ((!owned)) || ! cmp -s -- "$source_file" "$target"; then
    if [[ ! -d $directory ]]; then install -d -m 0755 -- "$directory"; fi
    stage=$(mktemp -- "$directory/.ventoy-safe-server-init.XXXXXXXX")
    trap 'rm -f -- "$stage"' EXIT
    install -m 0755 -- "$source_file" "$stage"
    staged=$(identity "$stage")
    # Both are ours until publication completes. A retry recognizes either
    # side of the rename, while an independent replacement has another inode.
    if ((owned)); then
        record "$current" "$staged"
        [[ ! -L $target && -f $target && $(identity "$target") == "$current" ]] || exit 1
        mv -fT -- "$stage" "$target"
    else
        record "$staged"
        ln -T -- "$stage" "$target"
        rm -- "$stage"
    fi
    current=$staged
fi
if command -v restorecon >/dev/null; then restorecon "$target"; fi
record "$current"
