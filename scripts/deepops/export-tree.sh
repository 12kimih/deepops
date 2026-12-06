#!/usr/bin/env bash
# Sourced by the commit hooks (pre-commit.sh, config-pre-commit.sh): a tree exactly as it
# is being committed, in a throwaway worktree, so the checks read neither a peer's
# unstaged edits nor untracked files in a shared clone, and change nothing there.
#
#   export_tree <repository> <tree-ish> <directory>
#   drop_tree   <repository> <directory>
#
# The worktree's index holds <tree-ish> (HEAD stays the repository's), so `git diff
# --cached` there is what is being committed. What the checks read but no commit holds
# is linked from <repository>: the Kubespray checkout and the Galaxy content, which
# only their installers change. The site config, when it is a checkout of its own, is
# its committed HEAD in a throwaway worktree of its own beside the tree: linked, the
# checks read its working files, which a peer edits in a shared clone, so one commit's
# check judged pages and settings no commit held, and passed once the peer was done.
# scripts/push.sh reads committed config too.
export_tree() {
    local repo="$1" tree="$2" dir="$3" path
    # A killed run's copy is swept with its directory (scratch.sh); its entry goes here.
    git -C "${repo}" worktree prune
    git -C "${repo}" worktree add --quiet --detach --no-checkout "${dir}" HEAD
    git -C "${dir}" read-tree "${tree}"
    git -C "${dir}" checkout-index --all --force
    for path in submodules/kubespray roles/galaxy collections config; do
        if [ -e "${repo}/${path}" ]; then
            rmdir "${dir}/${path}" 2>/dev/null || true  # an empty submodule directory
            if [ -e "${dir}/${path}" ]; then
                continue
            elif [ "${path}" = config ] && own_checkout "${repo}/config"; then
                git -C "${repo}/config" worktree prune
                git -C "${repo}/config" worktree add --quiet --detach "${dir}.config" HEAD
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
        git --git-dir="${common}" worktree remove --force "${config}" >/dev/null 2>&1 || true
    fi
    git -C "$1" worktree remove --force "$2" >/dev/null 2>&1 || true
}

# A hook runs with git's GIT_* variables set for the repository it serves; commands on
# another repository or worktree must not inherit them.
clear_git_env() {
    local name
    while IFS='=' read -r name _; do
        unset "${name}"
    done < <(env | grep -E '^GIT_[A-Z_]+=' || true)
}
