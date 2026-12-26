#!/usr/bin/env bash
# git pre-commit hook (installed by scripts/setup.sh): the repository checks
# (.pre-commit-config.yaml) on exactly what is being committed. pre-commit run by itself
# stashes every unstaged change in the working tree for the length of the checks
# (`git checkout -- .`): in a clone several people work in, their edits vanished
# meanwhile and could be lost on the restore. Here the staged tree goes to a throwaway
# worktree and the checks run there, on the staged files; the working tree is not
# touched, and nothing untracked in it can make a commit pass.
set -euo pipefail
here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=scripts/deepops/export-tree.sh
. "${here}/export-tree.sh"
# shellcheck source=scripts/deepops/scratch.sh
. "${here}/scratch.sh"
remote=origin branch=main said_by=commit pages=judged
# shellcheck source=scripts/deepops/config-tree.sh
. "${here}/config-tree.sh"

# Under git's own GIT_INDEX_FILE (a partial commit uses a temporary index).
repo="$(git rev-parse --show-toplevel)"
tree="$(git write-tree)"
mapfile -d '' -t files < <(git diff --cached --name-only --diff-filter=d -z)
clear_git_env

local_caches
# The one environment pre-commit makes for its hooks stays with the clone: a batch job has a
# /tmp of its own, and made it anew for each commit.
PRE_COMMIT_HOME="$(git -C "${repo}" rev-parse --path-format=absolute --git-common-dir)/deepops-pre-commit"
export PRE_COMMIT_HOME
work=""
scratch_dir work hook
on_exit 'cd /; drop_tree "${repo}" "${work}/tree"; drop_config_tree; scratch_drop "${work}"'
if [ -n "${DEEPOPS_CHECK_WHOLE:-}" ] && [ "${DEEPOPS_CONFIG_DIR:-}" != none ] && [ -e "${repo}/config" ]; then
    # What it proves is the push's proof: of the config the push will have, made from this
    # tree, and its config/ is that one.
    config="$(readlink -f "${DEEPOPS_CONFIG_DIR:-${repo}/config}")"
    export_tree "${repo}" "${tree}" "${work}/tree" "${work}/config"
    cd "${work}/tree"
    make_config_tree
    ln -s "${config_tree_dir}" "${work}/config"
    export DEEPOPS_CONFIG_DIR="${config_tree_dir}"
else
    export_tree "${repo}" "${tree}" "${work}/tree"
    cd "${work}/tree"
fi
export DEEPOPS_CHECK_TREE="${tree}"  # what a whole check's pass is recorded under (check.sh)
# The file list keeps pre-commit from stashing; with nothing but deletions staged,
# every file is checked.
if [ "${#files[@]}" -gt 0 ]; then args=(--files "${files[@]}"); else args=(--all-files); fi
# The checkout's shared environment follows its lock before uv touches it
# (scripts/deepops/worktree.py; a checkout of before that tool has none to move).
if [ -L "${repo}/.venv" ] && [ -f "${repo}/scripts/deepops/worktree.py" ]; then
    python3 "${repo}/scripts/deepops/worktree.py" env --quiet "${repo}"
fi
if ! UV_PROJECT_ENVIRONMENT="${repo}/.venv" uv run --project "${repo}" --locked -- \
        pre-commit run --hook-stage pre-commit --show-diff-on-failure "${args[@]}"; then
    echo "The checks ran on a copy of what is staged: make any fix shown above in your files and stage it." >&2
    exit 1
fi
