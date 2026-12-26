#!/usr/bin/env bash
# Sourced by the commit hooks (pre-commit.sh, config-pre-commit.sh): a tree exactly as it
# is being committed, in a throwaway worktree, so the checks read neither a peer's
# unstaged edits nor untracked files in a shared clone, and change nothing there.
#
#   export_tree <repository> <tree-ish> <directory> [<config>]
#   drop_tree   <repository> <directory>
#
# The worktree's index holds <tree-ish> (HEAD stays the repository's), so `git diff
# --cached` there is what is being committed. What the checks read but no commit holds
# is linked from <repository>: the submodules' checkouts and the Galaxy content, which
# only their installers change, and the Python environment, as a worktree has it
# (scripts/deepops/worktree.py): a step that finds .venv there finds it here, and its pass
# there is one here (scripts/deepops/check_cache.py). The site config, when it is a checkout of its own, is
# its committed HEAD in a throwaway worktree of its own beside the tree: linked, the
# checks read its working files, which a peer edits in a shared clone, so one commit's
# check judged pages and settings no commit held, and passed once the peer was done.
# scripts/push.sh reads committed config too, in a tree of its own it names (<config>).
# Each worktree is a run's of this host (scratch.sh, scratch_worktree_reason).
# shellcheck source=scripts/deepops/scratch.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/scratch.sh"
export_tree() {
    local repo="$1" tree="$2" dir="$3" config="${4:-}" path
    # A killed run's copy is swept with its directory (scratch.sh); its entry goes here.
    scratch_prune_worktrees "${repo}"
    git -C "${repo}" worktree add --quiet --lock --reason "$(scratch_worktree_reason)" --detach --no-checkout "${dir}" HEAD
    git -C "${dir}" read-tree "${tree}"
    git -C "${dir}" checkout-index --all --force
    local -a submodules=()
    if [ -f "${dir}/.gitmodules" ]; then
        mapfile -t submodules < <(git -C "${dir}" config -f .gitmodules --get-regexp '\.path$' | cut -d' ' -f2-)
    fi
    for path in "${submodules[@]}" roles/galaxy collections .venv config; do
        if [ "${path}" = config ] && [ -n "${config}" ]; then
            ln -s "${config}" "${dir}/config"
        elif [ -e "${repo}/${path}" ]; then
            rmdir "${dir}/${path}" 2>/dev/null || true  # an empty submodule directory
            if [ -e "${dir}/${path}" ]; then
                continue
            elif [ "${path}" = config ] && own_checkout "${repo}/config"; then
                scratch_prune_worktrees "${repo}/config"
                git -C "${repo}/config" worktree add --quiet --lock --reason "$(scratch_worktree_reason)" --detach "${dir}.config" HEAD
                ln -s "${dir}.config" "${dir}/config"
            else
                ln -s "${repo}/${path}" "${dir}/${path}"
            fi
        fi
    done
}

# Whether DIR is the top of a git checkout (not a directory inside another one).
own_checkout() {
    local top
    top="$(git -C "$1" rev-parse --show-toplevel 2>/dev/null)" || return 1
    [ "$(readlink -f "${top}")" = "$(readlink -f "$1")" ]
}

drop_tree() {
    local config common
    config="$(readlink "$2/config" 2>/dev/null || true)"
    if [ "${config}" = "$2.config" ] && common="$(git -C "${config}" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)"; then
        git --git-dir="${common}" worktree remove --force --force "${config}" >/dev/null 2>&1 || true
    fi
    scratch_worktree_remove "$1" "$2"
}

# A hook runs with git's GIT_* variables set for the repository it serves; commands on
# another repository or worktree must not inherit them.
clear_git_env() {
    local name
    while IFS='=' read -r name _; do
        unset "${name}"
    done < <(env | grep -E '^GIT_[A-Z_]+=' || true)
}
