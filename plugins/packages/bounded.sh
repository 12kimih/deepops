#!/bin/sh
# bounded SECONDS [--fetch] COMMAND..: one dnf or apt-get transaction whose download is
# tried again and ends in time. COMMAND's packages are fetched into the package manager's
# own cache first (dnf --downloadonly, apt-get --download-only), again when a transfer broke
# or stalled, all tries within SECONDS; then COMMAND itself runs from that cache, never
# ended halfway and never waiting for a server. dnf is held to it (-C), as it may read a
# newer index in between; apt reads one only when told to, and its --no-download refuses a
# package file on the host. With --fetch it stops before that: the caller installs.
#
# A download that is not through in SECONDS, or in six tries, fails with nothing installed;
# the packages that came stay in the cache for the next run. Any other failure (a package no
# repository has, a transaction refused) is COMMAND's own, at once. What the fetch printed
# shows only when it failed: standard output is the transaction's.
#
# POSIX sh, run by every way deepops calls dnf or apt-get (deepops_package_bounded,
# roles/deepops_paths; plugins/action/repo_package.py; a build container's own copy).
end=$(($(date +%s) + $1)) limit=$1 tries=6 pause=10
shift
only=false
if [ "$1" = --fetch ]; then only=true; shift; fi
said=$(mktemp) || exit 1
trap 'rm -f "$said"' EXIT
case " $* " in
*" dnf "*) fetch=--downloadonly cached=-C ;;
*" apt-get "*) fetch=--download-only cached= ;;
*) echo "bounded: neither dnf nor apt-get in: $*" >&2; exit 2 ;;
esac
while :; do
    left=$((end - $(date +%s))) rc=124
    [ "$left" -le 0 ] || { rc=0; LC_ALL=C timeout -k 30 "$left" "$@" "$fetch" >"$said" 2>&1 || rc=$?; }
    [ "$rc" != 0 ] || break
    # The last error is what ended it: dnf also names a repository it passes over.
    if [ "$rc" != 124 ] && ! grep -E '^(Error|E): ' "$said" | tail -n 1 |
        grep -qE 'Error downloading packages|Failed to download metadata|Failed to fetch|Unable to fetch|files failed to download'; then
        cat "$said" >&2
        exit "$rc"
    fi
    tries=$((tries - 1))
    if [ "$rc" = 124 ] || [ "$tries" = 0 ] || [ $((end - $(date +%s))) -le "$pause" ]; then
        tail -n 20 "$said" >&2
        echo "bounded: not downloaded within $limit seconds or six tries, nothing installed: $*" >&2
        exit 124
    fi
    sleep "$pause"
done
if $only; then exit 0; fi
# A refresh is the fetch's: the cache it left is what is installed.
n=$#
while [ "$n" -gt 0 ]; do
    [ "$1" = --refresh ] || set -- "$@" "$1"
    shift
    n=$((n - 1))
done
"$@" ${cached:+"$cached"}
