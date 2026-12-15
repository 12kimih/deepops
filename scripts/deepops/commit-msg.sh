#!/usr/bin/env bash
# git commit-msg hook (installed by scripts/setup.sh): the commit-msg hooks of
# .pre-commit-config.yaml on the message. pre-commit's own hook stashes every unstaged
# change in the working tree meanwhile, as at pre-commit (scripts/deepops/pre-commit.sh);
# naming the message file as the one file to check keeps it from stashing, and the
# message is all these hooks read.
set -euo pipefail
repo="$(git rev-parse --show-toplevel)"
# The checkout's shared environment follows its lock before uv touches it
# (scripts/deepops/worktree.py; a checkout of before that tool has none to move).
if [ -L "${repo}/.venv" ] && [ -f "${repo}/scripts/deepops/worktree.py" ]; then
    python3 "${repo}/scripts/deepops/worktree.py" env --quiet "${repo}"
fi
UV_PROJECT_ENVIRONMENT="${repo}/.venv" uv run --project "${repo}" --locked -- \
    pre-commit run --hook-stage commit-msg --commit-msg-filename "$1" --files "$1"
# The push guards on the commit about to be made (git, this hook's parent, says whether
# it amends): the committing tree's, or the hook's own in a tree of before them.
guards="${repo}/scripts/deepops/commit-guards.sh"
[ -x "${guards}" ] || guards="$(dirname "$(readlink -f "$0")")/commit-guards.sh"
exec "${guards}" "$1" "${PPID}"
