"""Whether a unit runs with older files or an older program than its host holds: the one
judgment of it, for a restart in the middle of a role's tasks (systemd_unit, state
current) and for one made by a handler (roles/restart_due).

    sh -c JUDGE sh UNIT [PATH..]    a line per finding, nothing for a unit that is current:
        off              it does not run and is to be started
        ran              a oneshot that ran and ended well: nothing is to be started (one that
                         no unit refers to is unloaded as it ends, its run forgotten: off)
        newer PATH       PATH changed after the unit started: its own files (the unit, its
                         drop-ins and their directory, where a removed one shows, the
                         program its ExecStart= names) and the PATHs given, a directory
                         standing for the files in it
        replaced PATH    the program that runs is no longer the one installed there: a
                         package replaced it and started nothing

A run that changed a file and stopped before its restart leaves the file right, so the next
run, asking what it changed itself, restarted nothing: a database server went on with the
certificate it had until that ended (2026-12-26). What the host holds says it whichever run,
package or person wrote it.

A service counts from the start of its main process, any other unit from when it became
active, both to the microsecond. What systemctl set-property wrote (*.control) is
applied to the running unit, a drop-in of every service (service.d) is no matter of this
one, and a file from the future (a clock set back) would be newer for ever: none of them
counts. The unit's files are read as systemd names them, so a caller
that wrote one reloads systemd first or names it.
"""

PROGRAM = r"""
pid=$(systemctl show -P MainPID "$1" 2>/dev/null); exe=$(readlink "/proc/${pid:-0}/exe" 2>/dev/null)
case $exe in *' (deleted)') exe=${exe% (deleted)}; [ ! -e "$exe" ] || echo "replaced $exe" ;; esac
"""

JUDGE = (
    r"""
u=$1; shift
get() { systemctl show --timestamp=us+utc -P "$1" "$u" 2>/dev/null; }
case $u in *.service) began=ExecMainStartTimestamp ;; *) began=ActiveEnterTimestamp ;; esac
case $(get ActiveState) in
  active|activating|reloading) ;;
  *) [ "$(get Type)/$(get Result)/$(get ExecMainStatus)" = oneshot/success/0 ] && [ -n "$(get ExecMainStartTimestamp)" ] ||
       { echo off; exit 0; }
     echo ran ;;
esac
since=$(get $began); [ -n "$since" ] || exit 0
for f in $(get FragmentPath) $(get DropInPaths) $(get ExecStart | sed -n 's/^{ path=\([^ ;]*\) ;.*/\1/p'); do
  case $f in *.control/*|*/service.d/*|*/timer.d/*|*/socket.d/*|*/path.d/*) ;; *) set -- "$@" "$f" ;; esac
done
now=$(date -u '+%F %T.%N UTC')
find -L "$@" "/etc/systemd/system/$u.d" -maxdepth 8 -name __pycache__ -prune -o \
  -newermt "${since#* }" ! -newermt "$now" -printf 'newer %p\n' 2>/dev/null | sort -u
set -- "$u"
"""
    + PROGRAM
)


def unit_name(name):
    """NAME as systemd has it: a name without a type is a service's."""
    known = ("service", "socket", "timer", "path", "mount", "automount", "target", "slice", "swap", "scope")
    return name if name.rpartition(".")[2] in known and "." in name else f"{name}.service"


def judged(stdout):
    """("off", "ran" or "" for a unit that runs, [why it is not current, ...]) of JUDGE's or
    PROGRAM's output."""
    lines = (stdout or "").splitlines()
    said = {"newer ": "{} changed after it started", "replaced ": "{} was replaced under it"}
    whys = [text.format(line[len(k) :]) for line in lines for k, text in said.items() if line.startswith(k)]
    return next((word for word in ("off", "ran") if word in lines), ""), whys
