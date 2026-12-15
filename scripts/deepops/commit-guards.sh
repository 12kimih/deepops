#!/usr/bin/env bash
# The push guards (pre-push.sh: no silent reversal, the message standard, no site data)
# on a commit as it is about to be made, from what is staged and its message: what a push
# would refuse is said at the commit (commit-msg.sh), not after a push's full check of
# minutes (refused twice so, 2026-12-15). They judge what a push of the commit would
# send: it with the branch's earlier commits that origin/main lacks, for a stack is
# pushed whole (a warning about the earlier ones is what let two reversals reach a
# push); with no origin/main, the commit alone.
#
#   commit-guards.sh MESSAGE_FILE [GIT_PID]
#
# GIT_PID is the git committing: its arguments say whether it amends HEAD (the commit's
# parents are then HEAD's). A merge's are HEAD and MERGE_HEAD. The commit object made
# here is never referenced; git gc takes it.
set -euo pipefail
here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
git_dir="$(git rev-parse --git-dir)"
parents=()
if head="$(git rev-parse -q --verify HEAD)"; then
    if [ -n "${2:-}" ] && grep -qx -- --amend <<<"$(tr '\0' '\n' <"/proc/$2/cmdline" 2>/dev/null)"; then
        read -r -a parents < <(git rev-list --parents -n 1 HEAD | cut -s -d' ' -f2-) || true
    else
        parents=("${head}")
        if [ -f "${git_dir}/MERGE_HEAD" ]; then mapfile -t -O 1 parents <"${git_dir}/MERGE_HEAD"; fi
    fi
fi
args=()
for parent in "${parents[@]}"; do args+=(-p "${parent}"); done
commit="$(git stripspace --strip-comments <"$1" | git commit-tree "$(git write-tree)" "${args[@]}")"
base="$(git rev-parse -q --verify refs/remotes/origin/main || true)"
[ -n "${base}" ] || base="${parents[0]:-0000000000000000000000000000000000000000}"
if ! printf 'HEAD %s refs/heads/commit %s\n' "${commit}" "${base}" | "${here}/pre-push.sh"; then
    echo "commit-guards: a push sends this commit with the branch's commits origin/main lacks, and would be refused for those named above; fix them first (an earlier one: git rebase -i, reword or redo it)" >&2
    exit 1
fi
