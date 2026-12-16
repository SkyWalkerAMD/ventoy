# Some terminals display systemd's OSC 3008 metadata as ordinary text.
# Run after 80-systemd-osc-context.sh, before the first login prompt.
[ -n "${BASH_VERSION-}" ] || return 0
case $- in *i*) ;; *) return 0 ;; esac
[ "${VENTOY_KEEP_OSC_CONTEXT-}" != 1 ] || return 0

__ventoy_filter_osc_context() {
    local index prefix='$(__systemd_osc_context_ps0)'
    # Earlier systemd versions use a different, paired OSC 8003 sequence.
    [[ ${PS0-} != *']8003;start='* ]] || return 0
    for index in "${!PROMPT_COMMAND[@]}"; do
        if [ "${PROMPT_COMMAND[index]}" = __systemd_osc_context_precmdline ]; then
            unset 'PROMPT_COMMAND[index]'
        fi
    done
    while [[ ${PS0-} == "$prefix"* ]]; do
        PS0=${PS0#"$prefix"}
    done
}
__ventoy_filter_osc_context
unset -f __ventoy_filter_osc_context
