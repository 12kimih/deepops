#!/usr/bin/env bash
# slurmstepd gives it no environment but the job's numbers (deepops_system_path).
export PATH={{ deepops_system_path }}
. '{{ slurm_config_dir }}/shared/lib/log.sh'
{% raw %}
# slurmstepd runs it as root when a step's processes outlive SIGKILL by UnkillableStepTimeout
# (slurm.conf UnkillableStepProgram), and drains the node when it returns, whatever it did:
# "Kill task failed".
#
# One such process waits on a FUSE mount (sshfs, a container's squashfuse) whose daemon
# answers no more: a request the daemon has taken is waited for whatever signal comes, and
# where the daemon itself waits on its mount neither ever ends. The kernel ends the wait when
# the connection is aborted (Documentation/filesystems/fuse.rst: "Most powerful method, always
# works"). Aborted is a connection
#   - that belongs to the user of a process of the job that did not end,
#   - on which a request waits, now and two seconds later (the same connection: its number is
#     given again as soon as it is free, the inode of its directory is not),
#   - and that nobody else has: no mount namespace of a process outside the job lists it; or,
#     where the host's does, and with it those of its services, the user has no process outside
#     the job on this node, so its daemon was the job's and has been killed with it.
# By who has it elsewhere and not by the job's own list: the directories of a job (/tmp) are
# unmounted by the time, and with them the mounts in them.
#
# Where that ended every process, the job's epilog returns the node to service
# (epilog.d/15-all-unkillable-step), by the note left here.
proc_root=/proc
connections=/sys/fs/fuse/connections
cgroup_root=/sys/fs/cgroup
notes_dir=/run/slurm-unkillable
look_again=2
wait_seconds=20

say() { part_log slurm-unkillable "job ${SLURM_JOB_ID-}: $*"; }

# The job's directory in Slurm's hierarchy is its SLUID from 26.05 on, job_ID before.
[[ "${SLURM_JOB_ID-}" =~ ^[0-9]+$ ]] || exit 0
job="(${SLURM_JOB_SLUID:-job_$SLURM_JOB_ID}|job_$SLURM_JOB_ID)"
in_job() { local text; { text=$(<"$proc_root/$1/cgroup"); } 2>/dev/null && [[ "$text" =~ slurmstepd[^/]*\.scope/$job(/|$) ]]; }

# uid_of PID: its real user into $uid.
uid_of() {
    local key
    uid=''
    while read -r key uid _; do [ "$key" != Uid: ] || return 0; done 2>/dev/null <"$proc_root/$1/status"
    return 1
}

stuck=()
declare -A users
for dir in "$cgroup_root"/system.slice/*slurmstepd*.scope/{"${SLURM_JOB_SLUID:-job_$SLURM_JOB_ID}","job_$SLURM_JOB_ID"}; do
    [ -d "$dir" ] || continue
    while read -r pid; do
        # slurmstepd's own are root's.
        if uid_of "$pid" && [ "$uid" != 0 ]; then stuck+=("$pid") users[$uid]=1; fi
    done < <(find "$dir" -name cgroup.procs -exec cat {} + 2>/dev/null | sort -un)
done
[ "${#stuck[@]}" -gt 0 ] || { say "no process of the job is left"; exit 0; }

waits_on() { local n; { n=$(<"$connections/$1/waiting"); } 2>/dev/null && [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -gt 0 ]; }
candidates=()
for dir in "$connections"/[0-9]*; do
    id=${dir##*/}
    which=$(stat -c %u:%i "$dir" 2>/dev/null) || continue
    if [ -n "${users[${which%:*}]-}" ] && waits_on "$id"; then candidates+=("$id:$which"); fi
done
[ "${#candidates[@]}" -gt 0 ] || { say "processes ${stuck[*]} do not end, and no FUSE mount of theirs waits: the node stays drained"; exit 0; }
sleep "$look_again"

# Who has them is read after the wait, right before the abort.
# The connections a mountinfo lists, by the number of their device, as fusectl names them.
fuse_mounts() {
    awk '{ for (i = 7; i <= NF && $i != "-"; i++); if ($(i + 1) !~ /^fuse(blk)?(\.|$)/) next
           split($3, dev, ":"); print dev[1] * 1048576 + dev[2] }' "$1" 2>/dev/null
}
declare -A seen elsewhere on_host others
while read -r id; do on_host[$id]=1; done < <(fuse_mounts "$proc_root/1/mountinfo")
host_ns=$(readlink "$proc_root/1/ns/mnt")
while read -r pid ns; do
    ! in_job "$pid" || continue
    if uid_of "$pid" && [ -n "${users[$uid]-}" ]; then others[$uid]=$pid; fi
    if [ "$ns" = "$host_ns" ] || [ -n "${seen[$ns]-}" ]; then continue; fi
    seen[$ns]=1
    while read -r id; do elsewhere[$id]=$pid; done < <(fuse_mounts "$proc_root/$pid/mountinfo")
done < <(cd "$proc_root" && find [0-9]* -maxdepth 2 -path '*/ns/mnt' -printf '%H %l\n' 2>/dev/null)

aborted=0
for one in "${candidates[@]}"; do
    IFS=: read -r id owner inode <<<"$one"
    if [ "$(stat -c %u:%i "$connections/$id" 2>/dev/null)" != "$owner:$inode" ]; then
        say "FUSE connection $id has ended"
    elif [ -z "${on_host[$id]-}" ] && [ -n "${elsewhere[$id]-}" ]; then
        say "FUSE connection $id is left: process ${elsewhere[$id]} outside the job has it mounted"
    elif [ -n "${on_host[$id]-}" ] && [ -n "${others[$owner]-}" ]; then
        say "FUSE connection $id is left: the host has it mounted, and user $owner has process ${others[$owner]} outside the job"
    elif waits_on "$id" && echo 1 >"$connections/$id/abort"; then
        aborted=$((aborted + 1))
        say "aborted FUSE connection $id of user $owner, on which a request waited"
    fi
done
[ "$aborted" -gt 0 ] || { say "processes ${stuck[*]} do not end, and none of the FUSE mounts that wait is this job's alone: the node stays drained"; exit 0; }

for ((i = 0; i < wait_seconds * 5; i++)); do
    left=()
    for pid in "${stuck[@]}"; do if in_job "$pid"; then left+=("$pid"); fi; done
    [ "${#left[@]}" -gt 0 ] || break
    sleep 0.2
done
if [ "${#left[@]}" -gt 0 ]; then
    say "processes ${left[*]} do not end all the same: the node stays drained"
    exit 0
fi
install -d -m 0700 "$notes_dir" && : >"$notes_dir/$SLURM_JOB_ID"
say "every process has ended"
{% endraw %}
