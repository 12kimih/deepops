#!/bin/sh
# fetched SECONDS COMMAND..: one command that brings something from another server, ended
# when it takes longer than SECONDS and tried three times in all. A connection that stalls is no
# error to docker, wwctl or git: each waited for it as long as it took, a deploy with it, its
# lock held. For what keeps what came (Docker's layers, Warewulf's cache, git's objects), so
# that another try goes on from there. A package transaction has bounded.sh instead, whose
# second half must never be ended.
#
# COMMAND's output and exit status are its last try's; 124 when that one took too long.
#
# POSIX sh, run by every task that fetches so (deepops_fetched, roles/deepops_paths).
set -eu
limit=$1
shift
for left in 2 1 0; do
    rc=0
    timeout -k 30 "$limit" "$@" || rc=$?
    [ "$rc" != 0 ] || exit 0
    [ "$rc" != 124 ] || echo "fetched: not through within $limit seconds, $left tries left: $1" >&2
    [ "$left" = 0 ] || sleep 10
done
exit "$rc"
