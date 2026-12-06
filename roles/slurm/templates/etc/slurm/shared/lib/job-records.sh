#!/usr/bin/env bash
# The jobs on this node, as this node's own prolog and epilog record them: one file per
# job in a directory only root reads, named by the job id and holding the job's uid.
#
# Sourced by prolog.sh (job_record_add), epilog.sh (job_record_drop) and
# shared/bin/run-parts.sh (job_record_other), so the epilog can tell whether the user
# has another job here without asking slurmctld (prolog_epilog.html: Prolog and Epilog
# "should not call Slurm commands"). A job's record exists from the start of its
# prolog to its epilog, whatever its processes do: a job allocated here with no step
# running, or suspended, still has one. The directory is under /run, so a reboot,
# which ends every job, empties it; a record whose epilog never ran (slurmd lost the
# job) only defers that user's last-job cleanup on this node until then.
#
# Nothing here may fail its caller: each function returns a status and the caller
# logs. job_records_dir is set by the caller before sourcing (the tests point it at
# a fixture).

: "${job_records_dir:?job_records_dir must be set by the caller}"

# job_record_add JOBID UID
#   Records that JOBID of UID runs here. Returns 1 when it could not.
job_record_add() {
    local job="$1" uid="$2" tmp
    [[ "$job" =~ ^[0-9]+$ && "$uid" =~ ^[0-9]+$ ]] || return 1
    install -d -o root -g root -m 0700 -- "$job_records_dir" 2>/dev/null \
        || mkdir -p -m 0700 -- "$job_records_dir" 2>/dev/null || return 1
    [ -d "$job_records_dir" ] && [ ! -L "$job_records_dir" ] || return 1
    tmp=$(mktemp "$job_records_dir/.$job.XXXXXX" 2>/dev/null) || return 1
    printf '%s\n' "$uid" >"$tmp" && mv -f -- "$tmp" "$job_records_dir/$job" && return 0
    rm -f -- "$tmp"
    return 1
}

# job_record_drop JOBID
#   Removes JOBID's record. Returns 1 when one is left behind.
job_record_drop() {
    local job="$1"
    [[ "$job" =~ ^[0-9]+$ ]] || return 1
    rm -f -- "$job_records_dir/$job" 2>/dev/null
    [ ! -e "$job_records_dir/$job" ]
}

# job_record_other UID JOBID
#   Is a job of UID other than JOBID recorded here? Returns 0 yes, 1 no, 2 cannot
#   tell (the directory cannot be read, or a record holds no uid).
job_record_other() {
    local uid="$1" job="$2" file name content
    [ -e "$job_records_dir" ] || return 1
    [ -d "$job_records_dir" ] && [ -r "$job_records_dir" ] && [ -x "$job_records_dir" ] || return 2
    for file in "$job_records_dir"/*; do
        [ -e "$file" ] || continue
        name="${file##*/}"
        [[ "$name" =~ ^[0-9]+$ ]] || continue
        [ "$name" != "$job" ] || continue
        # A record its own epilog removes meanwhile is no job here.
        if ! { content=$(<"$file"); } 2>/dev/null; then
            [ -e "$file" ] || continue
            return 2
        fi
        [[ "$content" =~ ^[0-9]+$ ]] || return 2
        [ "$content" != "$uid" ] || return 0
    done
    return 1
}
