#!/bin/sh
# Stands in front of a command of the host that acts on it (tests/lib/host_guard.py puts
# it in PATH under the command's name): a check reached past its stand-in. Refused, and
# written to DEEPOPS_HOST_GUARD_LOG, which fails the check's step. Reading is let through
# where a test may read the host (systemctl show and the like, versions).
name=${0##*/}
here=${0%/*}
reads=false
case $name in
systemctl)
    # The verb is the first word that is no option; with none, systemctl lists the units
    # (its default command, systemctl(1)), as ansible's systemd_service runs it bare to
    # learn whether systemctl works once `show` failed.
    verb=
    for arg in "$@"; do
        case $arg in
        -H* | -M* | --host* | --machine*) verb=another-host; break ;;
        -*) ;;
        *) [ -n "$verb" ] || verb=$arg ;;
        esac
    done
    case ${verb:-list-units} in
    show | cat | status | is-active | is-enabled | is-failed | is-system-running | list-* | get-default | \
        help) reads=true ;;
    esac
    ;;
loginctl) case ${1:-list-sessions} in list-* | show-* | *-status) reads=true ;; esac ;;  # bare: list-sessions
*) case "$*" in --version | -V | version | --help) reads=true ;; esac ;;
esac
if [ "$reads" = true ]; then
    # The host's command: the first behind this directory in PATH. A test's stand-in stands
    # before it and may be what called here.
    real=
    case ":$PATH:" in
    *":$here:"*) rest=":$PATH:" rest=${rest#*":$here:"}/usr/bin:/bin ;;
    *) rest=/usr/bin:/bin ;;
    esac
    IFS=:
    for dir in $rest; do
        if [ "$dir" != "$here" ] && [ -f "$dir/$name" ] && [ -x "$dir/$name" ]; then
            real=$dir/$name
            break
        fi
    done
    unset IFS
    [ -n "$real" ] || exit 127
    exec "$real" "$@"
fi
said="$name $*: refused, a check must not act on this host (tests/lib/host_guard.py)"
caller=$(tr '\0' ' ' <"/proc/$PPID/cmdline" 2>/dev/null)
echo "$said" >&2
[ -z "${DEEPOPS_HOST_GUARD_LOG:-}" ] || echo "$said; called by: $caller" >>"$DEEPOPS_HOST_GUARD_LOG"
exit 126
