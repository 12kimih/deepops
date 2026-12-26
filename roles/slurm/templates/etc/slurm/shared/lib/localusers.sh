# shellcheck shell=bash
# Sourced by the epilog parts that spare the operators listed in localusers.backup: their
# login sessions on a node outlive their jobs, so a user's last job must not kill their
# processes (40), revoke their SSH access (41), delete their files (42) or their IPC
# objects (43). The one decision, so no part reads the list its own way.
# Its messages go through part_log (log.sh), loaded here so every part that sources
# this library has it.
. '{{ slurm_config_dir }}/shared/lib/log.sh'

localusers_backup='{{ slurm_config_dir }}/localusers.backup'

# localusers_spared USER: 0 when the epilog leaves USER alone, 1 when it may clean up.
# A list that cannot be read is no evidence of absence: USER is spared, and it is
# logged. The list is one account per line, matched as a whole line, literally (names
# contain dots: `je.kim`; `grep -w` or an unanchored sed match substrings and regexes).
# Nor is a user without a name: where the directory does not answer Slurm, its name for
# one is the UID (uid_to_string of its src/common/uid.c), an operator's too. They are
# spared, and it is logged; the next epilog of a job of theirs with a name cleans up.
localusers_spared() {
    local rc=0
    if [[ -z "$1" || "$1" =~ ^[0-9]+$ ]]; then
        part_log slurm-epilog "no name for the user of UID ${SLURM_JOB_UID:-unknown} (${1:-none given}); leaving them alone"
        return 0
    fi
    grep -qxF -- "$1" "$localusers_backup" || rc=$?
    case "$rc" in
        0) return 0 ;;
        1) return 1 ;;
    esac
    part_log slurm-epilog "localusers lookup failed (grep rc=${rc}, ${localusers_backup}); leaving $1 alone"
    return 0
}
