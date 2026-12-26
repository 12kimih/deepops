#!/usr/bin/env bash
# Sourced by the repository's own scripts (check.sh, push.sh, the commit hooks): the one
# way they get a throwaway directory.
#
#   scratch_dir <variable> <name>   a private directory for this run, its path put in
#                                   <variable> (never $(...): the lock is this shell's)
#   scratch_drop "${dir}"           remove it (from the caller's EXIT trap)
#   on_exit '<command>'             the EXIT trap, run to its end however the shell
#                                   ends short of SIGKILL (below)
#   private_dir <path>              make PATH this account's own directory, or refuse
#   local_caches                    the tools' caches on the root's filesystem (below)
#   no_git_upkeep                   git's automatic upkeep for none of this run's commands
#   dead_git_locks <repository>     say the lock files a killed git left there
#
# A trap removes a directory only when the script gets to run it. A run killed outright
# (SIGKILL from a timeout, a closed session's process group) left its mktemp directory in
# /tmp, and a hook's copy of the tree stayed registered as a worktree: thousands of
# entries in a week (2026-12-06). So every run's directory lives under one per-person
# root with a lock file beside it, held open by the run and by every process it starts;
# the next run of any of these scripts removes each directory whose lock nobody holds.
# The lock is taken before its name is visible, so a starting run is never swept.
#
# DEEPOPS_SCRATCH_ROOT names the root (default: repo-scratch-<uid> in /tmp, not under a
# TMPDIR one of these scripts set for its children). Not XDG_RUNTIME_DIR: logind removes
# it when the account's last session ends, under a push still running, and it is memory.
# A name in /tmp is predictable, so the root is used only as the caller's own
# (private_dir): another account that made it first gets a refusal, never the run. Its name does not say whose
# repository it serves on purpose: the tests' temporary files live under it, and a file
# under a directory named for deepops reads as made by deepops
# (plugins/module_utils/deepops_marks.py), which is what those tests tell apart. The
# root and every run's directory are named in [A-Za-z0-9_-] alone and kept short: the
# same files pass through checks of a path's characters (a playbook refused a mount
# under "check.XXXXXX" for its dot) and sockets are made under them (108 bytes at most).

# PATH as a directory of this account alone, made 0700 when missing. Refused (status 1,
# said on stderr) when it is a link or no directory, or another account owns it: made
# first by someone else, it could hold or redirect what a run puts there. One of this
# account's that others could enter is closed (chmod 700).
private_dir() {
    local dir="$1" owner
    mkdir -m 700 -- "${dir}" 2>/dev/null || true
    if [ -L "${dir}" ] || [ ! -d "${dir}" ]; then
        echo "${dir}: not a directory of this account's (a link, or no directory); remove it or name another (DEEPOPS_SCRATCH_ROOT)" >&2
        return 1
    fi
    owner="$(stat -c %u -- "${dir}")"
    if [ "${owner}" != "$(id -u)" ]; then
        echo "${dir}: owned by uid ${owner}, not this account; remove it or name another (DEEPOPS_SCRATCH_ROOT)" >&2
        return 1
    fi
    [ "$(stat -c %a -- "${dir}")" = 700 ] || chmod 700 -- "${dir}"
}

scratch_root() {
    printf '%s\n' "${DEEPOPS_SCRATCH_ROOT:-/tmp/repo-scratch-$(id -u)}"
}

# A run's directory, its lock, and the bytecode Python compiled for its files: with
# PYTHONPYCACHEPREFIX set, that goes to the prefix's mirror of the directory's path, not
# into the directory, and a run's paths are never used again (199,000 files of runs long
# gone filled an account's file limit, 2026-12-13).
_scratch_remove() {
    local dir="$1"
    chmod -R u+rwx "${dir}" 2>/dev/null || true
    rm -rf "${dir}" "${dir}.lock"
    [ -z "${PYTHONPYCACHEPREFIX:-}" ] || rm -rf "${PYTHONPYCACHEPREFIX}${dir}"
}

# The directories of runs that are gone: no process holds their lock. Bytecode mirrored
# for a directory no longer there goes too (left by a run removed before the above).
scratch_sweep() {
    local root lock dir
    root="$(scratch_root)"
    [ -d "${root}" ] || return 0
    for lock in "${root}"/*.lock; do
        [ -e "${lock}" ] || continue
        if flock -n "${lock}" true 2>/dev/null; then
            _scratch_remove "${lock%.lock}"
        fi
    done
    if [ -n "${PYTHONPYCACHEPREFIX:-}" ]; then
        for dir in "${PYTHONPYCACHEPREFIX}${root}"/*; do
            [ -e "${dir}" ] && [ ! -e "${root}/${dir##*/}" ] && rm -rf "${dir}"
        done
    fi
    # A run killed between taking its lock and naming it; a minute covers a starting one.
    find "${root}" -maxdepth 1 -name '.pending.*' -mmin +1 -delete 2>/dev/null || true
    return 0
}

scratch_dir() {
    local _variable="$1" _name="$2" _root _pending _dir _fd
    _root="$(scratch_root)"
    mkdir -p -- "$(dirname -- "${_root}")"
    private_dir "${_root}" || return 1
    scratch_sweep
    # Held under a name the sweep does not read until the lock is taken.
    _pending="$(mktemp "${_root}/.pending.XXXXXX")"
    exec {_fd}>"${_pending}"
    flock "${_fd}"
    _dir="$(mktemp -d "${_root}/${_name}-XXXXXX")"
    mv "${_pending}" "${_dir}.lock"
    printf -v "${_variable}" '%s' "${_dir}"
}

# A run's worktree is locked with this host's name and the run's process
# (scratch_worktree_reason), so that `git worktree prune` keeps it: prune drops the entry of
# every worktree whose directory it cannot see, and a clone on shared storage holds runs of
# several hosts, each under its own host's /tmp (2026-12-21: a prune on one host dropped a
# worktree in another host's /tmp, and git failed in it). git-worktree(1) has lock for one
# "stored on a portable device or network share which is not always mounted". So these
# scripts never prune: scratch_prune_worktrees removes the entries of runs that are gone,
# and nothing of a person's own. A directory not to be seen does not say its run is gone:
# each Slurm job on a host may have a /tmp of its own, and one job's check took the tree
# from under another's (2026-12-26). Gone is a run of this host whose process is, killed
# with its job or not, and one of any host after SCRATCH_RUN_DAYS: a compute node may not
# see another check for months.
SCRATCH_RUN_DAYS=2
scratch_worktree_reason() {
    printf 'scratch run on %s by %s\n' "$(uname -n)" "$(_scratch_process "$$")"
}

# PID and when it started (/proc/PID/stat, field 22), which no later process shares.
_scratch_process() {
    local stat
    stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 0
    stat="${stat##*) }"  # past the command name, which may hold spaces
    # shellcheck disable=SC2086 # split into its fields
    set -- "$1" ${stat}
    printf '%s-%s\n' "$1" "${21}"
}

scratch_prune_worktrees() {
    local repo="$1" line path="" admin run
    while IFS= read -r line; do
        case "${line}" in
            "worktree "*) path="${line#worktree }" ;;
            "locked scratch run on "*)
                [ ! -e "${path}" ] || continue
                run="${line##* by }"
                if [ "${line}" = "locked scratch run on $(uname -n) by ${run}" ]; then
                    [ "$(_scratch_process "${run%-*}")" != "${run}" ] || continue
                else
                    admin="$(grep -lxF -- "${path}/.git" "$(git -C "${repo}" rev-parse --path-format=absolute --git-common-dir)"/worktrees/*/gitdir 2>/dev/null | head -1)"
                    [ -n "${admin}" ] && [ -n "$(find "${admin%/gitdir}/locked" -mtime "+${SCRATCH_RUN_DAYS}" 2>/dev/null)" ] || continue
                fi
                git -C "${repo}" worktree remove --force --force "${path}" >/dev/null 2>&1 || true
                ;;
        esac
    done < <(git -C "${repo}" worktree list --porcelain 2>/dev/null)
}

# A locked worktree goes only with --force twice.
scratch_worktree_remove() {
    git -C "$1" worktree remove --force --force "$2" >/dev/null 2>&1 || true
}

# on_exit COMMAND: COMMAND (one string, as trap takes it) as this shell's EXIT trap. INT, TERM and HUP end
# the shell (status 128+N), and from the first of them on every one is ignored: a second
# (a process group stopped twice, Ctrl-C pressed again) arriving while the shell ends ran
# the signal's trap again, whose exit skipped COMMAND, and a check's steps ran on with
# no one to end them. Commands COMMAND starts inherit the ignored signals.
on_exit() {
    local sig
    # shellcheck disable=SC2064 # COMMAND is a string to run then, as trap takes it
    trap "trap '' INT TERM HUP; $1" EXIT
    for sig in INT:130 TERM:143 HUP:129; do
        # shellcheck disable=SC2064 # the status is fixed now, on purpose
        trap "trap '' INT TERM HUP; exit ${sig#*:}" "${sig%%:*}"
    done
}

scratch_drop() {
    local dir="$1"
    [ -n "${dir}" ] || return 0
    case "${dir}" in
        "$(scratch_root)"/*) ;;
        *) return 0 ;;
    esac
    _scratch_remove "${dir}"
}

# Check slots: at most so many checks of this account run at once on this host, however
# they were started (a commit hook, by hand, scripts/push.sh and its train): ten hook
# runs beside a push's check each took a few CPUs' share of a quota of eight, and work
# of minutes took most of an hour. A slot is a file under <root>/check-slots, held with
# flock for the life of the check (the kernel lets it go when the holder ends, however it
# ends: nothing stale stays). general-<n> are for every check; hook-0 is kept for a
# commit hook's (kind hook), which otherwise waited behind full checks of half an hour;
# push-0 for the check of scripts/push.sh (DEEPOPS_CHECK_PRIORITY=push, kind push). Each
# of the two takes a general one only when its own is held.
# Waiters are served in the order they came: each holds a ticket in check-waiters, locked
# like a slot, and leaves a free slot to an earlier one that may take it (polling alone
# left one waiting 48 minutes while later ones got in). A push waits behind no one.
#
#   check_slot_take <variable> <general> [hook]   wait for a slot and hold it; its fd in
#                                                 <variable>
#   check_slots_held                              the shares held now, its own too: one a
#                                                 slot, two for push-0 (the queue waits on it)
#
# While it waits it says which runs hold the slots, at once and every CHECK_SLOT_SAY
# seconds (60): on stderr, and on the terminal, which a commit hook's output reaches
# only once the hook ends.
check_slot_dir() {
    printf '%s/check-slots\n' "$(scratch_root)"
}

_check_slot_say() {
    { printf '%s\n' "$1" >/dev/tty; } 2>/dev/null || true
    printf '%s\n' "$1" >&2
}

# Whether a run that came before ticket $2 (in directory $1) still waits for a slot it and
# this one may both take: a general one ($3 general), or the hooks' ($3 hook).
_check_slot_owed() {
    local ticket fd
    for ticket in "$1"/*; do
        [[ -e "${ticket}" && "${ticket##*/}" < "$2" ]] || continue
        [[ "$3" = general || "${ticket}" = *-hook ]] || continue
        { exec {fd}<"${ticket}"; } 2>/dev/null || continue  # served meanwhile
        if flock -n -s "${fd}"; then
            rm -f -- "${ticket}"  # its run is gone
        else
            exec {fd}<&-
            return 0
        fi
        exec {fd}<&-
    done
    return 1
}

check_slot_take() {
    local _variable="$1" _general="$2" _kind="${3:-check}" _dir _line _names=() _n _fd _waited=0 _said=-1
    local _every _held _ticket="" _ticket_fd _pending
    [ "${DEEPOPS_CHECK_PRIORITY:-}" != push ] || _kind=push
    _dir="$(check_slot_dir)"
    _line="$(scratch_root)/check-waiters"
    mkdir -p -- "$(dirname -- "$(scratch_root)")"
    private_dir "$(scratch_root)" && private_dir "${_dir}" && private_dir "${_line}" || return 1
    [ "${_kind}" = check ] || _names+=("${_kind}-0")
    for ((_n = 0; _n < _general; _n++)); do _names+=("general-${_n}"); done
    _every="${CHECK_SLOT_SAY:-60}"
    if [ "${_kind}" != push ]; then
        # Locked before its name is visible, so no other run takes it for a dead one's.
        _ticket="$(date +%s%N)-$$-${_kind}"
        _pending="$(mktemp "${_line}/.pending.XXXXXX")"
        exec {_ticket_fd}>"${_pending}"
        flock "${_ticket_fd}"
        mv -- "${_pending}" "${_line}/${_ticket}"
    fi
    while :; do
        for _n in "${_names[@]}"; do
            if [ -n "${_ticket}" ] && _check_slot_owed "${_line}" "${_ticket}" "${_n%-*}"; then continue; fi
            exec {_fd}<>"${_dir}/${_n}"
            if flock -n "${_fd}"; then
                # Who holds it, for a run that waits: truncated in place, the lock is on the inode.
                printf 'pid %s, %s, %s, since %s\n' "$$" "${_kind}" "${PWD}" "$(date '+%H:%M:%S')" >"${_dir}/${_n}"
                printf -v "${_variable}" '%s' "${_fd}"
                check_slot_shares=1
                # shellcheck disable=SC2034  # check.sh reads it
                [ "${_n}" != push-0 ] || check_slot_shares=2
                if [ -n "${_ticket}" ]; then
                    rm -f -- "${_line}/${_ticket}"
                    exec {_ticket_fd}>&-
                fi
                [ "${_said}" -lt 0 ] || _check_slot_say "check: slot ${_n} taken after ${_waited}s"
                return 0
            fi
            exec {_fd}>&-
        done
        if [ $((_waited - _said)) -ge "${_every}" ] || [ "${_said}" -lt 0 ]; then
            _held="$(cat -- "${_names[@]/#/${_dir}/}" 2>/dev/null | paste -sd ';' -)"
            _check_slot_say "check: waiting ${_waited}s for one of ${#_names[@]} check slots, held by: ${_held}"
            _said="${_waited}"
        fi
        sleep 2
        _waited=$((_waited + 2))
    done
}

check_slots_held() {
    local slot count=0 fd
    for slot in "$(check_slot_dir)"/*; do
        [ -e "${slot}" ] || continue
        exec {fd}<"${slot}"
        if ! flock -n -s "${fd}"; then
            count=$((count + 1))
            [[ "${slot}" != */push-0 ]] || count=$((count + 1))
        fi
        exec {fd}<&-
    done
    echo "${count}"
}

# Full-check passes, by what was checked: the deepops tree (HEAD's, with nothing
# uncommitted) and the site config's (its HEAD's tree, clean; "none" without one; a
# config that is no git checkout is never recorded). scripts/check.sh records a full
# pass; scripts/push.sh lets into its queue only a commit whose tree passed, and skips
# the queue's check when that very pair passed (nothing moved under it since).
#
#   check_pass_key <deepops dir> <config dir or "none"> [tree]   the key, or nothing (status
#                                                          1); TREE: the tree object the
#                                                          directory is a copy of (a hook's)
#   check_pass_file <key>                                  where its record lives
check_pass_key() {
    local dir="$1" config="$2" tree="${3:-}" ctree
    if [ -z "${tree}" ]; then
        [ -z "$(git -C "${dir}" status --porcelain 2>/dev/null)" ] || return 1
        tree="$(git -C "${dir}" rev-parse 'HEAD^{tree}' 2>/dev/null)" || return 1
    fi
    if [ "${config}" = none ] || [ ! -e "${config}" ]; then
        ctree=none
    else
        git -C "${config}" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 1
        [ -z "$(git -C "${config}" status --porcelain 2>/dev/null)" ] || return 1
        ctree="$(git -C "${config}" rev-parse 'HEAD^{tree}')" || return 1
    fi
    printf '%s-%s\n' "${tree}" "${ctree}"
}

check_pass_file() {
    printf '%s/deepops-check-passes/%s\n' "$(git rev-parse --path-format=absolute --git-common-dir)" "$1"
}

# The caches the checks read, on the scratch root's filesystem: a home may be a shared,
# busy or capped disk (a push held the queue 15 minutes while `go vet` waited on
# ~/.cache/go-build, and one role's lint opened 3,000 files under a home bytecode cache).
# A cache that resolves to another filesystem moves under <root>/cache, for this process
# and what it starts; one already on that filesystem stays (CI's restored uv cache). It
# fills again by itself when it is gone.
#
#   local_caches   export the variables of the caches that move
_filesystem() {  # the device of PATH, or of its nearest directory that exists
    local path="$1"
    while [ ! -e "${path}" ] && [ "${path}" != / ] && [ "${path}" != . ]; do path="$(dirname -- "${path}")"; done
    stat -L -c %d -- "${path}"
}

local_caches() {
    local root xdg here pair name current
    root="$(scratch_root)"
    mkdir -p -- "$(dirname -- "${root}")"
    private_dir "${root}" && private_dir "${root}/cache" || return 1
    here="$(_filesystem "${root}")"
    xdg="${XDG_CACHE_HOME:-${HOME}/.cache}"
    # Each with the default its tool uses; XDG_CACHE_HOME is ansible-lint's and others'.
    local -a caches=(
        "UV_CACHE_DIR=${UV_CACHE_DIR:-${xdg}/uv}"
        "PIP_CACHE_DIR=${PIP_CACHE_DIR:-${xdg}/pip}"
        "PRE_COMMIT_HOME=${PRE_COMMIT_HOME:-${xdg}/pre-commit}"
        "GOCACHE=${GOCACHE:-${xdg}/go-build}"
        "GOMODCACHE=${GOMODCACHE:-${GOPATH:-${HOME}/go}/pkg/mod}"
        "XDG_CACHE_HOME=${xdg}"
    )
    # Unset, bytecode goes beside its source, where the checkout is.
    [ -z "${PYTHONPYCACHEPREFIX:-}" ] || caches+=("PYTHONPYCACHEPREFIX=${PYTHONPYCACHEPREFIX}")
    for pair in "${caches[@]}"; do
        name="${pair%%=*}" current="${pair#*=}"
        [ "$(_filesystem "${current}")" = "${here}" ] || export "${name}=${root}/cache/${name}"
    done
}

# git's gc and maintenance after a commit, a fetch or a rebase: not in what a batch job runs,
# whose end may come in the middle of it, nor under the push queue's lock.
no_git_upkeep() {
    local n="${GIT_CONFIG_COUNT:-0}"
    export "GIT_CONFIG_KEY_${n}=maintenance.auto" "GIT_CONFIG_VALUE_${n}=false"
    export "GIT_CONFIG_KEY_$((n + 1))=gc.auto" "GIT_CONFIG_VALUE_$((n + 1))=0"
    export GIT_CONFIG_COUNT=$((n + 2))
}

# git holds its lock files for moments and says of one only "File exists". One of a minute or
# more is a killed git's, or a stuck one's: said here by name, with its age, its owner and who
# may hold it. Status 1 when there is one.
dead_git_locks() {
    local common own lock age may gc found=0
    common="$(git -C "$1" rev-parse --path-format=absolute --git-common-dir)" || return 0
    own="$(git -C "$1" rev-parse --path-format=absolute --git-dir)"
    while IFS= read -r lock; do
        found=1 age=$(($(date +%s) - $(stat -c %Y -- "${lock}")))
        # The gits of this host that were there when it was made.
        may="$(ps -eo pid=,etimes=,comm=,args= | awk -v age="${age}" \
            '$3 ~ /^git/ && $2 >= age { p = $1; $1 = $2 = $3 = ""; printf "; may be held by process %s here:%s", p, substr($0, 3, 100) }')"
        echo "a lock of git's is in the way: ${lock}" >&2
        echo "  made $(stat -c '%y by %U' -- "${lock}" | sed 's/\.[0-9]*//'), $((age / 60)) min ago${may}" >&2
        if [ -z "${may}" ]; then
            gc="$(cat "${common}/gc.pid" 2>/dev/null || true)"
            echo "  no git of this host is as old: it was killed holding it, here or on another host (a batch job's end kills what the job started)${gc:+; the last upkeep was process ${gc% *} on ${gc#* }}" >&2
            echo "  when no git of yours runs on another host either: rm '${lock}'" >&2
        fi
    done < <(find "${common}" "${own}" -maxdepth 1 -name '*.lock' ! -name 'deepops-*' -mmin +1 2>/dev/null | sort -u
             find "${common}/refs" -name '*.lock' -mmin +1 2>/dev/null)
    return "${found}"
}
