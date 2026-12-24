#!/usr/bin/env bash
# This could all be done with run-parts using regexes on ubuntu.
# However, centos' version of run-parts is just a simple bash script with no useful flags.
set -e
. '{{ slurm_config_dir }}/shared/lib/log.sh'

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 parts_dir"
    exit 1
fi
parts_dir=$1

# Logging never fails the run: a missing /dev/log (journald restarting) must not drain
# the node.
log () {
    part_log slurm "$@"
}

# Where each part's output goes (slurm_log_files in roles/slurm_paths).
parts_log="{{ slurm_log_files['slurm-prolog-epilog'] }}"

# Nothing here asks slurmctld: prolog_epilog.html, "should not call Slurm commands (e.g.
# squeue, scontrol, sacctmgr, etc)". Each answer comes from the node: the job's own
# environment, the jobs this node's prolog recorded, and the kernel's view of whose
# processes these are.
epilog_proc_root=/proc
job_scope_lib='{{ slurm_config_dir }}/shared/lib/epilog-job-scope.sh'
job_records_dir='{{ slurm_job_records_dir }}'
job_records_lib='{{ slurm_config_dir }}/shared/lib/job-records.sh'
localusers_lib='{{ slurm_config_dir }}/shared/lib/localusers.sh'

# Does the job have the node to itself? Only then may the *-exclusive-* parts run: they
# act on the whole node (the page cache). slurmd says so in SLURM_JOB_EXCLUSIVE, from
# the job's credential (prolog_epilog.html: "Set to NO, NODE, USER, MCS, or TOPO
# (exclusive disposition for the job; see squeue --Format Exclusive", Prolog and
# Epilog), NODE for a whole-node allocation (--exclusive, or a partition with
# Exclusive=NODE). OverSubscribe "does not encode exclusivity" (man squeue): on a
# partition with OverSubscribe=NO every job reads NO, and taking that for exclusive ran
# these parts for every job on shared nodes (2026-11-23: other jobs' GPU processes were
# killed). A value missing or not understood skips them. No part changes a device's
# state for a job to undo after it: the CPU and GPU settings are the node's own policy
# (roles/power_policy), so nothing a job's prolog set can be left behind when its epilog
# does not run (2026-11-24: three nodes kept the powersave governor an epilog part set).
exclusive=0
if compgen -G "$parts_dir/*-exclusive-*" >/dev/null; then
    case "${SLURM_JOB_EXCLUSIVE-}" in
        NODE) exclusive=1 ;;
        NO|USER|MCS|TOPO) ;;
        *) log "[WARN] no usable SLURM_JOB_EXCLUSIVE for job ${SLURM_JOB_ID} ('${SLURM_JOB_EXCLUSIVE-}'); not running the node-wide parts." ;;
    esac
fi

# Is this the user's last job on the node? Only then may the *-lastuserjob-* parts run.
# Asked of the node, two ways, either "another job" enough to skip them:
# - the jobs this node's prolog recorded (shared/lib/job-records.sh): one from the
#   start of its prolog to its epilog, whatever its processes do (a job allocated here
#   with no step running, or suspended, has one); epilog.sh has dropped this job's own;
# - the kernel: Slurm has killed the ending job's processes and removed its cgroups
#   before the epilog, so a process of this user still in a job cgroup is another
#   job's, or one of the ending job's Slurm could not kill.
# With PrologFlags=Serial (the role's) a job placed here meanwhile has not started its
# prolog: slurmd runs prologs and epilogs under one prolog_serial_mutex
# (slurmd_common.c run_prolog, run_epilog).
#
# When either view cannot be established (no numeric uid, an unreadable record or
# cgroup file, a process of the user in Slurm's hierarchy but in no job) the answer is
# the safe one: another job may be here. The cleanup is deferred to the next job's
# epilog; it is never guessed at.
#
# root's jobs and the operators' (localusers.backup, shared/lib/localusers.sh) run none
# of these parts, whichever part a site adds: the guard is here, once, not in each part
# (the runtime-directory and enroot parts had none, and removed an operator's while
# their login session used it).
#
# On a node people also log in to (slurm_node_takes_logins) nobody's job runs them: a
# process in no job is a login's, not what a job left (2026-12-24: the end of a job
# killed its user's SSH session on a standalone server).
last_user_job=0
takes_logins={{ 1 if slurm_node_takes_logins | bool else 0 }}
if [ "$takes_logins" = 1 ]; then
    log "People log in to this node; not running the last-user-job scripts."
elif compgen -G "$parts_dir/*-lastuserjob-*" >/dev/null; then
    # `.` on a missing file must not take the whole epilog down under set -e.
    if ! { [ -r "$localusers_lib" ] && . "$localusers_lib"; }; then
        log "[WARN] cannot load ${localusers_lib}; not running the last-user-job scripts for ${SLURM_JOB_USER-}."
    elif [ "${SLURM_JOB_UID-}" = 0 ] || [ "${SLURM_JOB_USER-}" = root ]; then
        log "Job ${SLURM_JOB_ID-} is root's; not running the last-user-job scripts."
    elif localusers_spared "${SLURM_JOB_USER-}"; then
        log "${SLURM_JOB_USER-} is an operator (localusers.backup); not running the last-user-job scripts."
    elif ! { [ -r "$job_scope_lib" ] && . "$job_scope_lib" && [ -r "$job_records_lib" ] && . "$job_records_lib"; }; then
        log "[WARN] cannot load ${job_scope_lib} or ${job_records_lib}; assuming another job of ${SLURM_JOB_USER} may be here."
    elif ! epilog_resolve_uid; then
        log "[WARN] no numeric uid for ${SLURM_JOB_USER}; assuming another job may be here."
    elif [ "$epilog_uid" = 0 ]; then
        log "${SLURM_JOB_USER} is uid 0; not running the last-user-job scripts."
    else
        record_rc=0
        job_record_other "$epilog_uid" "${SLURM_JOB_ID-}" || record_rc=$?
        cgroup_rc=0
        epilog_other_job_present "$epilog_uid" || cgroup_rc=$?
        if [ "$record_rc" = 0 ]; then
            log "Another job of ${SLURM_JOB_USER} is recorded on this node; not running the last-user-job scripts."
        elif [ "$cgroup_rc" = 0 ]; then
            log "Another job of ${SLURM_JOB_USER} has processes on this node (found by cgroup); not running the last-user-job scripts."
        elif [ "$record_rc" = 1 ] && [ "$cgroup_rc" = 1 ]; then
            last_user_job=1
        else
            log "[WARN] could not read the job records or the cgroup membership of the processes of ${SLURM_JOB_USER}; assuming another job may be here."
        fi
    fi
fi
# Scripts that decide per process (40-lastuserjob-processes) read this to know
# whether the user has no other job here, which is when orphans may be reaped.
export EPILOG_LAST_USER_JOB="$last_user_job"

# Re-implement run-parts since on centos it is just a bash script with no useful flags.
failed=0
for script in "$parts_dir"/*; do
    if [ ! -x "$script" ]; then
        log "Skipping $script because it is not executable."
        continue
    fi
    if [[ "$script" == *"-exclusive-"* ]] && [ "$exclusive" = 0 ]; then
        log "Skipping $script because the job does not have the node to itself."
        continue
    fi
    if [[ "$script" == *"-lastuserjob-"* ]] && [ "$last_user_job" = 0 ]; then
        log "Skipping $script: it runs only after a user's last job, on a node people do not log in to."
        continue
    fi
    log "Running $script ..."
    if ! $script >>"$parts_log" 2>&1; then
        log "[ERROR] $script failed. Check the log at $parts_log for more details."
        failed=1
    fi
done

if [ "$failed" = "1" ]; then
    log "One or more scripts failed."
    exit 1
fi
