#!/usr/bin/env bash
# Sourced by the repository's own scripts (check.sh, push.sh, the commit hooks): the one
# way they get a throwaway directory.
#
#   scratch_dir <variable> <name>   a private directory for this run, its path put in
#                                   <variable> (never $(...): the lock is this shell's)
#   scratch_drop "${dir}"           remove it (from the caller's EXIT trap)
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
# TMPDIR one of these scripts set for its children). Its name does not say whose
# repository it serves on purpose: the tests' temporary files live under it, and a file
# under a directory named for deepops reads as made by deepops
# (plugins/module_utils/deepops_marks.py), which is what those tests tell apart. The
# root and every run's directory are named in [A-Za-z0-9_-] alone and kept short: the
# same files pass through checks of a path's characters (a playbook refused a mount
# under "check.XXXXXX" for its dot) and sockets are made under them (108 bytes at most).

scratch_root() {
    printf '%s\n' "${DEEPOPS_SCRATCH_ROOT:-/tmp/repo-scratch-$(id -u)}"
}

# The directories of runs that are gone: no process holds their lock.
scratch_sweep() {
    local root lock dir
    root="$(scratch_root)"
    [ -d "${root}" ] || return 0
    for lock in "${root}"/*.lock; do
        [ -e "${lock}" ] || continue
        if flock -n "${lock}" true 2>/dev/null; then
            dir="${lock%.lock}"
            chmod -R u+rwx "${dir}" 2>/dev/null || true
            rm -rf "${dir}" "${lock}"
        fi
    done
    # A run killed between taking its lock and naming it; a minute covers a starting one.
    find "${root}" -maxdepth 1 -name '.pending.*' -mmin +1 -delete 2>/dev/null || true
    return 0
}

scratch_dir() {
    local _variable="$1" _name="$2" _root _pending _dir _fd
    _root="$(scratch_root)"
    mkdir -p "${_root}"
    chmod 700 "${_root}"
    scratch_sweep
    # Held under a name the sweep does not read until the lock is taken.
    _pending="$(mktemp "${_root}/.pending.XXXXXX")"
    exec {_fd}>"${_pending}"
    flock "${_fd}"
    _dir="$(mktemp -d "${_root}/${_name}-XXXXXX")"
    mv "${_pending}" "${_dir}.lock"
    printf -v "${_variable}" '%s' "${_dir}"
}

scratch_drop() {
    local dir="$1"
    [ -n "${dir}" ] || return 0
    case "${dir}" in
        "$(scratch_root)"/*) ;;
        *) return 0 ;;
    esac
    chmod -R u+rwx "${dir}" 2>/dev/null || true
    rm -rf "${dir}" "${dir}.lock"
}
