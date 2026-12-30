#!/usr/bin/env bash
# Sourced by scripts/push.sh and, for a whole check, the commit hook (pre-commit.sh): the site
# config a change of deepops is judged with, as a push of it will leave the config.
#
#   make_config_tree    config_tree_dir: a throwaway tree of the site config ${config}, its
#                       origin's main with the checkout's own commits on top and the pages
#                       regenerated from the deepops tree this runs in; "none" without a
#                       config, the config itself when it is no git checkout
#   drop_config_tree    remove it (from the caller's EXIT trap)
#   fetch <repository>  its origin's main, one fetch of the clone at a time
#
# The caller sets config ("" for none), remote and branch, said_by (who speaks) and pages:
# "pushed" commits them as the push sends them, through the config's hooks, which judge them
# by deepops' HEAD; "judged" is for a tree that no commit holds yet. A commit's hook judged
# them by the checkout's own config, which lags its origin until sync.py moves it, and
# refused each landing after a push had changed them (2026-12-26).
# shellcheck shell=bash disable=SC2154,SC2034  # the caller's variables, and its results
python="${DEEPOPS_PYTHON:-.venv/bin/python}"
[[ -x "${python}" ]] || python=python3
config_pages=""
config_tree=""
config_base=""
config_scratch=""
# Fetches of several checkouts of one clone at once race for its refs: one at a time.
fetch() {
    (flock 8; git -C "$1" fetch -q "${remote}" "${branch}") 8>>"$(git -C "$1" rev-parse --path-format=absolute --git-common-dir)/deepops-fetch.lock"
}

drop_config_tree() {
    if [[ -n "${config_tree}" ]]; then
        scratch_worktree_remove "${config}" "${config_tree}"
        scratch_drop "${config_scratch}"
        config_tree=""
    fi
}
make_config_tree() {
    drop_config_tree
    config_pages=""
    if [[ -z "${config}" ]]; then
        config_tree_dir=none
        return 0
    fi
    if ! git -C "${config}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        config_tree_dir="${config}"
        return 0
    fi
    fetch "${config}"
    config_base="$(git -C "${config}" rev-parse "${remote}/${branch}")"
    scratch_dir config_scratch push
    config_tree="${config_scratch}/config"
    # A killed run's tree is swept with its directory (scratch.sh); its entry goes here.
    scratch_prune_worktrees "${config}"
    git -C "${config}" worktree add -q --lock --reason "$(scratch_worktree_reason)" --detach "${config_tree}" HEAD
    if ! git -C "${config_tree}" rebase -q --rebase-merges "${config_base}" >/dev/null 2>&1; then
        git -C "${config_tree}" rebase --abort >/dev/null 2>&1 || true
        echo "${said_by}: the config checkout's unpushed commits do not rebase onto ${remote}/${branch}; rebase them there first" >&2
        return 1
    fi
    config_tree_dir="${config_tree}"
    regenerate_pages
}

# The site's pages regenerated from this deepops, committed in the throwaway tree when
# they changed: config_pages is then that commit, pushed after deepops. The checkout's
# own unpushed commits go with it, so they must already sit on the config's origin
# (pushed as they are, the checkout stays level with its origin).
regenerate_pages() {
    [[ -f scripts/docs/generate.py ]] || return 0
    DEEPOPS_CONFIG_DIR="${config_tree}" "${python}" scripts/docs/generate.py --site >/dev/null
    [[ -n "$(git -C "${config_tree}" status --porcelain)" ]] || return 0
    # Behind its origin with no commits of its own it has none to go with them.
    if ! git -C "${config}" merge-base --is-ancestor "${config_base}" HEAD &&
        ! git -C "${config}" merge-base --is-ancestor HEAD "${config_base}"; then
        echo "${said_by}: this change regenerates the site config's pages, and the config checkout has unpushed commits behind ${remote}/${branch}; rebase or push them first" >&2
        return 1
    fi
    git -C "${config_tree}" add -A
    if [[ "${pages}" == judged ]]; then  # a commit's hook: these are not the ones to be pushed
        config_pages="$(git -C "${config_tree}" commit-tree "$(git -C "${config_tree}" write-tree)" -p HEAD -m pages)"
        git -C "${config_tree}" reset -q --soft "${config_pages}"
        return 0
    fi
    # Said here: this runs where set -e does not (make_config_tree || ...), and a refused
    # commit left the config's own HEAD to be pushed for the pages (2026-12-30).
    if ! DEEPOPS_REV="$(git rev-parse HEAD)" DEEPOPS_FROM="$(git rev-parse --show-toplevel)" \
        git -C "${config_tree}" commit -q \
        -m "docs: regenerate the pages from deepops $(git rev-parse --short=12 HEAD)"; then
        echo "${said_by}: the site config's hook refused the pages this change regenerates (above)" >&2
        return 1
    fi
    config_pages="$(git -C "${config_tree}" rev-parse HEAD)"
    echo "${said_by}: the site config's pages change with this push: $(git -C "${config_tree}" diff --name-only HEAD~1 | tr '\n' ' ')" >&2
}
