"""systemd_unit: ansible.builtin.systemd_service for every task that starts, stops,
enables or reloads a unit, previewed under --check even before the unit exists.

Under --check nothing is installed, so a unit a package or a template of the same run
brings does not exist yet, and systemd_service fails on it ("Could not find the
requested service"): fail2ban's preview failed on every node that did not have it yet
(2026-11), and so would any handler or later play that starts what this run installs.
systemd_unit takes systemd_service's arguments and runs exactly as it does; under
--check, for a unit that is not there yet, it reports what it would do once the run has
installed it as a change, and with --diff shows it as the diff.

A unit enabled already is enabled again, so the links its [Install] gained since are
made: ansible's systemd_service skips an enabled unit, so a container unit that gained
WantedBy=docker.service stayed down after Docker restarted (2026-11-22). systemctl
enable creates only the links that are missing and says so ("Created symlink"), which is
what reports the change; a name it refuses (an alias) is left as systemd_service set it.
systemctl enable reloads systemd each time, a link made or not, so it is told not to
(--no-reload) and systemd is reloaded for a new link alone: with the file server of a
mounted share gone a reload takes 90 s, its generators' time limit, in which PID 1 answers
nobody and a login waits (measured on systemd 255, 2026-12-26). For a service that also has an
init script systemctl has update-rc.d enable that one, which reloads systemd twice whatever it
is told; systemd_service had that done when it enabled the service, so it is left out
(SYSTEMCTL_SKIP_SYSV): it was every reload of an unchanged run but one (2026-12-27).

A unit one of its conditions keeps from starting (Condition*=, ExecCondition=: a GPU's unit
on a node without one) is off before the start and after it: that is no change, where
systemd_service reported one on every run.

A unit with nothing to disable (no [Install]: "static", as is-enabled says, with exit 0)
is not disabled: systemd_service took it for enabled, and disabled it as a change on every
run (2026-12-24), a state asked beside it or not (a mount unit another unit starts,
2026-12-27). So the disabling is a step of its own, after the rest, and one that
the unit's own account (UnitFileState) says is needed.

daemon_reload: due has systemd read its units again before the task acts, where that is due
by systemd's own account (plugins/module_utils/systemd_reload.py, one read of 0.1 s): a unit
file, a drop-in or a link changed since it last read them, by whichever task or run. A task
that starts, restarts or enables what a role just wrote says so, and one reload serves all
that changed together. daemon_reload: true reloads without asking: for what a site's or a
package's generator reads from elsewhere, which nobody can know (tests/task-rules lists
each with its reason). A reload runs every generator and holds PID 1 meanwhile, for 90 s
where the file server of a mounted share is gone, and a hundred tasks asked for one at
every run.

A task that enables a unit or reloads systemd then has systemd check the boot's
ordering (systemd-analyze verify default.target) and fails on a cycle, naming it. At
boot systemd breaks a cycle by deleting a start job: on two GPU nodes slurmd never
started (2026-11-26), from a power-cap unit still installed in its old form (After=
multi-user.target) and the power policy that orders itself after it and before slurmd.
A cycle may run through any unit on the host (a package's, one an older deploy left),
which no template test sees; this is where every role's units meet them.

A task that started or restarted a long-running service then watches it for SETTLE
seconds (the task's settle, default below; 0 leaves it) and fails when it failed, went
into a restart loop or ended by itself, with its last journal lines: systemd reports a simple service
started as soon as its process is, so a program that dies a second later passed as
started (the cluster bot restarted 40 times after a deploy that said ok, 2026-11-26). A
oneshot's start already waits for it to finish, so it is not watched: its failure fails
the start itself.

A start of a unit already starting waits for that start to end, as systemctl start
does: systemd_service takes "activating" for running and starts nothing, so a oneshot
its timer had begun passed as run before it ended, and the deploy read a textfile it
had not written yet (host-drift.service, 2026-12-13).

A repeating timer left with no next run has its unit run once now, which gives it one: a
timer counts OnUnitInactiveSec= and OnUnitActiveSec= from a run of its unit in this boot,
and an OnBootSec= already past counts only for a timer that never triggered (systemd keeps
the time of the last trigger over a reload, a restart and, with Persistent=, a boot). So a
weekly timer a deploy gave such times stood still, active, with nothing failed, whether it
was restarted or not (the GPU diagnostics, 2026-12-26). state=started asks for a timer
that runs its unit, so no role need remember it; a preview reports it.

state=current is a started unit that runs with what its host holds: restarted where one of
its own files changed since it started, one of the task's `reads` (a path or a list, a
directory standing for its files) did, or a package replaced the program it runs
(plugins/module_utils/deepops_unit_age.py), and left alone otherwise. It is how a role
restarts a unit it writes: "restarted if this run changed the file, else started" restarts
nothing after a run that stopped in between (2026-12-26). A oneshot that has run since the
boot runs again only for such a change, where it is enabled or another unit names it: one
nothing refers to is forgotten as it ends, and runs again each time. With `start: false` a unit that is off stays off,
one that is not installed too: a role that takes its files away from a unit of the
distribution's leaves that as it found it otherwise. In a preview the files are not written yet, so
`written` says whether the run would change one; a run takes no notice of it.

With `own_files: false` the unit's own files are left out: a role that writes a daemon a
drop-in only systemd reads (when to start it again) does not restart it for that. With
`reloads: true` the unit is one that reads its `reads` again at a reload (its
ExecReload=): it is reloaded where one of them changed since it started or was last
reloaded, whoever did either, and restarted only for a program that was replaced; its
own files are left out as well. The reload is asked of systemd each time, which
is where the next run learns of it.

A start or restart that failed carries the unit's last journal lines, so the run says
why (systemctl says only "see journalctl"): a textfile producer a deploy runs at once
(roles/textfile_keep, tasks_from: refresh) fails the deploy with what it printed.

In a node image (the Warewulf image play's chroot connection, the test of
deepops_image_build) no systemd runs: a unit's state there is its links, which systemctl
edits offline, and its units start when the image boots. A start, stop, reload or
daemon-reload would reach the build server's systemd (systemctl ignores them in a
chroot), and systemd_service warns on every call there, so the task masks, unmasks,
enables and disables with systemctl alone, a link it created or removed being the
change, and leaves the rest; every role's service tasks and handlers work in an image.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ansible.module_utils.parsing.convert_bool import boolean
from ansible.plugins.action import ActionBase

UTILS = Path(__file__).resolve().parents[1] / "module_utils"
sys.path.insert(0, str(UTILS))
from deepops_unit_age import JUDGE, a_reload_does, judged, unit_name  # noqa: E402

RELOAD = UTILS / "systemd_reload.py"

MISSING = "Could not find the requested service"
# The links of a unit that is enabled already, and no reload: systemd's, nor update-rc.d's.
ENABLE = ("env", "SYSTEMCTL_SKIP_SYSV=1", "systemctl", "enable", "--no-reload")
# systemd-analyze's report of a cycle: the cycle, each unit on it, the job it drops.
CYCLE = ("Found ordering cycle", "Found dependency on", "to break ordering cycle")
# How long a started service is watched: a program that fails at start (an import, its
# configuration) is gone within it, and systemd's own restart delay is longer.
SETTLE = 5
# On the host: watch unit $1 for $2 seconds. Exit 3 with what went wrong and its last
# journal lines when it failed, sits in a restart, restarted meanwhile, or ended by
# itself; exit 0 with its state otherwise, or "oneshot" for a unit that is not watched. A
# unit whose Condition*= or ExecCondition= kept it from starting is inactive by design.
SETTLE_SCRIPT = r"""
u="$1"; secs="$2"
[ "$(systemctl show -P Type "$u")" = oneshot ] && { echo oneshot; exit 0; }
before=$(systemctl show -P NRestarts "$u")
i=0
while [ "$i" -lt "$secs" ]; do
  sleep 1; i=$((i + 1))
  state=$(systemctl show -P ActiveState "$u")/$(systemctl show -P SubState "$u")
  now=$(systemctl show -P NRestarts "$u")
  case "$state" in
    failed/*|*/auto-restart) bad="$state" ;;
    inactive/*) [ "$(systemctl show -P ConditionResult "$u")/$(systemctl show -P Result "$u")" = yes/success ] &&
      bad="ended by itself ($state)" ;;
    *) [ "$now" != "$before" ] && bad="restarted $((now - before)) time(s)" ;;
  esac
  if [ -n "${bad:-}" ]; then
    echo "$bad"; journalctl -u "$u" -n 15 --no-pager -o cat 2>/dev/null; exit 3
  fi
done
echo "$state"
"""
# On the host: what says whether timer $1 will run its unit again.
TIMER_SCRIPT = r"""
systemctl show "$1" -p SubState -p TimersMonotonic
echo "UnitState=$(systemctl show -P ActiveState "$(systemctl show -P Unit "$1")")"
"""
TIMER_RUN = 'systemctl start --no-block "$(systemctl show -P Unit "$1")"'
REPEATS = ("OnUnitInactiveUSec=", "OnUnitActiveUSec=")
STATES = {
    "current": "start",
    "started": "start",
    "stopped": "stop",
    "restarted": "restart",
    "reloaded": "reload",
}
# What a unit's links can be set to in an image, systemd_service's order: mask, then enable.
OFFLINE = (("masked", "mask", "unmask"), ("enabled", "enable", "disable"))
# UnitFileState of a unit that has no link to remove.
DISABLED = {"disabled", "static", "transient"}
# systemctl is-enabled: states whose links enable leaves as they are (no [Install], or
# enabled through another unit or a generator).
NOT_LINKED = {"static", "indirect", "generated", "transient", "alias"}


def in_image(transport):
    """Whether the connection reaches a node image's root (deepops_image_build)."""
    return "chroot" in str(transport or "")


def offline_commands(args):
    """The systemctl commands that set the task's links in an image, in order."""
    name = args.get("name")
    if not name:
        return []
    return [[word if args[key] else other, name] for key, word, other in OFFLINE if args.get(key) is not None]


def link_changes(command_result):
    """The links systemctl reported creating or removing (none when it failed)."""
    if command_result.get("rc"):
        return []
    text = f"{command_result.get('stdout', '')}\n{command_result.get('stderr', '')}"
    return [
        line.strip() for line in text.splitlines() if line.strip().startswith(("Created symlink", "Removed"))
    ]


def offline_would_change(command, state):
    """Whether COMMAND ([verb, unit]) changes a unit `systemctl is-enabled` reports as
    STATE (its first line; "not-found" when there is none)."""
    verb = command[0]
    if verb == "mask":
        return state != "masked"
    if verb == "unmask":
        return state == "masked"
    if state in NOT_LINKED:
        return False
    return state not in ("enabled", "enabled-runtime") if verb == "enable" else state.startswith("enabled")


def describe(args):
    """What the task would do to a unit that does not exist yet, one step per line."""
    name = args.get("name") or "systemd"
    steps = ["reload systemd"] if args.get("daemon_reload") else []
    if args.get("masked") is not None:
        steps.append(f"{'mask' if args['masked'] else 'unmask'} {name}")
    if args.get("enabled") is not None:
        steps.append(f"{'enable' if args['enabled'] else 'disable'} {name}")
    if args.get("state") in STATES:
        steps.append(f"{STATES[args['state']]} {name}")
    return steps


def current_state(standing, whys, start=True, reload=False):
    """The systemd_service state that makes a unit current, from the judgment of it: a restart,
    or a RELOAD where that does; none for a oneshot that ran and has nothing new to run for,
    nor, without START, for one that is off."""
    if whys:
        return "reloaded" if reload else "restarted"
    return None if standing == "ran" or (standing == "off" and not start) else "started"


def ordering_cycles(text):
    """systemd-analyze verify's lines that report an ordering cycle, in order."""
    return [line.strip() for line in text.splitlines() if any(mark in line for mark in CYCLE)]


def watched(args, result):
    """Whether the task started a long-running service this run: state started or
    restarted, a change made, a service (not a timer, socket, mount or target)."""
    name = str(args.get("name") or "")
    unit_type = name.rsplit(".", 1)[1] if "." in name else "service"
    return (
        args.get("state") in ("started", "restarted")
        and bool(result.get("changed"))
        and not result.get("failed")
        and unit_type == "service"
    )


def starts_a_timer(args, result):
    """Whether the task asked for a running timer and did not fail."""
    name = str(args.get("name") or "")
    return (
        args.get("state") in ("started", "restarted") and name.endswith(".timer") and not result.get("failed")
    )


def no_next_run(shown):
    """Whether TIMER_SCRIPT's output is of a repeating timer that will not run its unit
    again: elapsed, with its unit not running. A timer meant to run once a boot has no time
    that repeats, and one whose unit runs or stays active waits for that to end."""
    lines = (shown or "").splitlines()
    return (
        "SubState=elapsed" in lines
        and any(line.startswith("TimersMonotonic=") and any(r in line for r in REPEATS) for line in lines)
        and any(line in ("UnitState=inactive", "UnitState=failed") for line in lines)
    )


def kept_off(properties):
    """Whether a unit is off because one of its conditions was looked at and did not hold, by
    its PROPERTIES (systemctl show's)."""
    if properties.get("ActiveState") != "inactive":
        return False
    looked = str(properties.get("ConditionTimestampMonotonic") or "0") != "0"
    return properties.get("Result") == "exec-condition" or (
        looked and properties.get("ConditionResult") == "no"
    )


def joins_a_start(args, result):
    """Whether state=started found the unit already starting (systemd_service's status,
    read before it acted) and so started nothing: the start must still be waited for."""
    return (
        args.get("state") == "started"
        and bool(args.get("name"))
        and not result.get("failed")
        and not result.get("changed")
        and (result.get("status") or {}).get("ActiveState") == "activating"
    )


def join_verb(result):
    """The systemctl verb that runs the unit now: start waits for a start already running,
    but on a unit waiting between two attempts of its Restart= it waits that out too
    (RestartSec=, minutes with RestartMaxDelaySec=); restart begins the attempt at once."""
    waiting = str((result.get("status") or {}).get("SubState") or "").startswith("auto-restart")
    return "restart" if waiting else "start"


def start_failed(args, result):
    """Whether the task asked to start or restart a unit and that failed."""
    return (
        args.get("state") in ("started", "restarted")
        and bool(args.get("name"))
        and bool(result.get("failed"))
    )


def settle_failure(rc, stdout):
    """What the watch found wrong (its first line, then the journal), or None."""
    if rc != 3:
        return None
    lines = (stdout or "").splitlines()
    return {"state": lines[0] if lines else "", "journal": lines[1:]}


class ActionModule(ActionBase):
    _reading = False

    def _update_module_args(self, module_name, module_args, task_vars, *args, **kwargs):
        super()._update_module_args(module_name, module_args, task_vars, *args, **kwargs)
        if self._reading:  # a read-only query: it runs in a preview too
            module_args["_ansible_check_mode"] = False

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        args = dict(self._task.args)
        settle = int(args.pop("settle", SETTLE))
        reads, written = args.pop("reads", None) or [], boolean(args.pop("written", False), strict=False)
        start, reloads, own = (args.pop(name, None) for name in ("start", "reloads", "own_files"))
        if in_image(getattr(self._connection, "transport", "")):
            return self.offline(args, result, task_vars)
        whys = []
        if args.get("state") == "current":
            reads = [reads] if isinstance(reads, str) else reads
            how = "" if own is None or boolean(own) else "--reads"
            how = "--reloads" if boolean(reloads or False) else how
            whys = self.make_current(args, reads, written, start is None or boolean(start), how, task_vars)
            # A reload that is asked for is made all the same: what starts the unit later is to
            # find its new file.
            if set(args) <= {"name", "daemon_reload"} and not args.get("daemon_reload"):
                return {**result, "changed": False, "msg": f"{args['name']} is left as it is"}
        elif {start, reloads, own} != {None} or (
            (reads or written) and args.get("state") not in ("stopped", "restarted")
        ):
            result.update(
                failed=True,
                msg="systemd_unit: reads, written, start, own_files and reloads go with state=current",
            )
            return result
        reloaded = args.get("daemon_reload") not in (None, False, "due")
        if args.get("daemon_reload") == "due":
            del args["daemon_reload"]
            said = self.reload_due(args.get("name"), task_vars)
            if said.get("failed"):
                return {**result, **said}
            if said["due"]:
                result["daemon_reload"] = (
                    f"{'would reload' if self._task.check_mode else 'reloaded'} systemd: {said['due']}"
                )
            reloaded = said["reloaded"]
            if set(args) <= {"name"}:  # nothing else was asked, or a unit left as it is
                result["changed"] = False
                if reloaded:
                    self.check_cycles(result, task_vars)
                return result
        asked = dict(args)
        disable = args.get("enabled") is False
        if disable:  # on its own, below; without anything else asked the module only looks
            del asked["enabled"]
            asked.setdefault("daemon_reload", False)
        result.update(
            self._execute_module(
                module_name="ansible.legacy.systemd_service", module_args=asked, task_vars=task_vars
            )
        )
        if whys and not result.get("failed"):
            verb = STATES[args["state"]]
            result[f"{args['state']}_for"] = whys
            result["diff"] = {"prepared": "".join(f"{verb} {args['name']}: {why}\n" for why in whys)}
        if self.started_nothing(args, result, task_vars):
            result["changed"] = False
        if joins_a_start(args, result) and not self._task.check_mode:
            # systemctl start joins the start job running and returns when it ends: a
            # oneshot's run, with its exit status.
            verb = join_verb(result)
            joined = self._execute_module(
                module_name="ansible.legacy.command",
                module_args={"argv": ["systemctl", verb, args["name"]]},
                task_vars=task_vars,
            )
            if verb == "restart":
                result["changed"] = True
            if joined.get("rc"):
                result["failed"] = True
                result["msg"] = (joined.get("stderr") or joined.get("stdout") or "").strip()
        if starts_a_timer(args, result) and self.timer_stands_still(args["name"], task_vars):
            result["changed"] = True
            result["msg"] = f"{args['name']} had no next run"
            if self._task.check_mode:
                result["diff"] = {"prepared": f"would run the unit of {args['name']}: it has no next run\n"}
            else:
                started = self.command(["sh", "-c", TIMER_RUN, "sh", args["name"]], task_vars)
                if started.get("rc") or self.timer_stands_still(args["name"], task_vars):
                    result["failed"] = True
                    result["msg"] += ", and has none after its unit was started: it would never run. " + (
                        started.get("stderr") or ""
                    )
        if start_failed(args, result) and not self._task.check_mode:
            journal = self._execute_module(
                module_name="ansible.legacy.command",
                module_args={
                    "argv": ["journalctl", "-u", args["name"], "-n", "15", "--no-pager", "-o", "cat"]
                },
                task_vars=task_vars,
            )
            lines = (journal.get("stdout") or "").splitlines()
            if lines:
                result["journal"] = lines
                result["msg"] = f"{result.get('msg', '')} Its journal: " + " | ".join(lines[-8:])
        if (
            args.get("enabled") is True
            and args.get("name")
            and not result.get("failed")
            and not self._task.check_mode
        ):
            linked = self._execute_module(
                module_name="ansible.legacy.command",
                module_args={"argv": [*ENABLE, args["name"]]},
                task_vars=task_vars,
            )
            created = [line for line in link_changes(linked) if line.startswith("Created symlink")]
            if created:
                self.command(["systemctl", "daemon-reload"], task_vars)
                result["changed"] = True
                result["links"] = created
        if (args.get("enabled") is True or reloaded) and not self._task.check_mode:
            self.check_cycles(result, task_vars)
        if settle > 0 and not self._task.check_mode and watched(args, result):
            watch = self._execute_module(
                module_name="ansible.legacy.command",
                module_args={"argv": ["sh", "-c", SETTLE_SCRIPT, "sh", args["name"], str(settle)]},
                task_vars=task_vars,
            )
            failure = settle_failure(watch.get("rc"), watch.get("stdout"))
            if failure:
                result["failed"] = True
                result["journal"] = failure["journal"]
                result["msg"] = (
                    f"{args['name']} did not stay up after the {args['state'][:-2]}: {failure['state']}. "
                    "Its journal: " + " | ".join(failure["journal"][-8:])
                )
        if disable and not result.get("failed"):
            self.disable(args, result, task_vars)
        return self.missing_in_check(args, result)

    def disable(self, args, result, task_vars):
        """Disable the task's unit where it has a link to remove (RESULT's status, read before
        the task acted), and say so in RESULT."""
        state = (result.get("status") or {}).get("UnitFileState")
        if state in DISABLED or (state == "generated" and self.is_enabled(args["name"], task_vars) == state):
            return  # an init script's unit is generated too, and is-enabled speaks for the script
        module_args = {"enabled": False, **{k: args[k] for k in ("name", "scope", "force") if k in args}}
        said = self._execute_module(
            module_name="ansible.legacy.systemd_service", module_args=module_args, task_vars=task_vars
        )
        result["changed"] = bool(result.get("changed") or said.get("changed"))
        result.update({k: said[k] for k in ("enabled", "failed", "msg") if k in said})

    def is_enabled(self, name, task_vars):
        """The first line of systemctl is-enabled, which a preview reads too."""
        self._reading = True
        try:
            said = self.command(["systemctl", "is-enabled", name], task_vars)
        finally:
            self._reading = False
        return ((said.get("stdout") or "").splitlines() or ["not-found"])[0].strip() or "not-found"

    def started_nothing(self, args, result, task_vars):
        """Whether all the task did was a start that the unit's conditions refused, as they had
        before it (systemd_service's status, read before it acted)."""
        if args.get("state") != "started" or not result.get("changed") or result.get("failed"):
            return False
        if self._task.check_mode or not kept_off(result.get("status") or {}):
            return kept_off(result.get("status") or {})
        shown = self.command(["systemctl", "show", args["name"]], task_vars).get("stdout") or ""
        return kept_off(dict(line.split("=", 1) for line in shown.splitlines() if "=" in line))

    def make_current(self, args, reads, written, start, how, task_vars):
        """Put what makes the task's unit current into ARGS' state, and return why a running
        one is restarted. The files are judged before systemd is reloaded, by their paths."""
        self._reading = True
        try:
            about = [how] * bool(how) + [unit_name(args["name"]), *map(str, reads)]
            said = self.command(["sh", "-c", JUDGE, "sh", *about], task_vars)
        finally:
            self._reading = False
        standing, whys = judged(said.get("stdout"))
        reload = how == "--reloads" and (not whys or a_reload_does(said.get("stdout")))
        if self._task.check_mode and written and standing != "off" and not whys:
            whys = ["this run would change what it reads"]
        args["state"] = current_state(standing, whys, start, reload)
        if args["state"] is None:
            del args["state"]
        return whys

    def reload_due(self, name, task_vars):
        """{due: why or "", reloaded} of systemd_reload.py, run on the host before NAME is
        acted on; a preview asks and reloads nothing."""
        acting = [] if self._task.check_mode else ["--reload"]
        self._reading = True
        try:
            done = self.command(
                ["python3", "-c", RELOAD.read_text(), *acting, *([name] if name else [])], task_vars
            )
        finally:
            self._reading = False
        if done.get("rc"):
            return {
                "failed": True,
                "msg": f"daemon-reload: {(done.get('stderr') or done.get('msg') or '').strip()}",
            }
        return json.loads(done["stdout"])

    def timer_stands_still(self, name, task_vars):
        self._reading = True
        try:
            shown = self.command(["sh", "-c", TIMER_SCRIPT, "sh", name], task_vars)
        finally:
            self._reading = False
        return no_next_run(shown.get("stdout"))

    def missing_in_check(self, args, result):
        if self._task.check_mode and result.get("failed") and MISSING in str(result.get("msg", "")):
            # Stopping or disabling what is not there is already done.
            steps = [s for s in describe(args) if not s.startswith(("stop ", "disable "))]
            line = (
                f"{', '.join(steps)} once this run installs it" if steps else "nothing to do: not installed"
            )
            return {
                "changed": bool(steps),
                "msg": f"would {line}" if steps else line,
                "diff": {"prepared": "".join(f"would {s}\n" for s in steps)},
            }
        return result

    def check_cycles(self, result, task_vars):
        """Fail RESULT on an ordering cycle among the units the host (or image) boots."""
        if result.get("failed"):
            return
        verified = self.command(["systemd-analyze", "verify", "default.target"], task_vars)
        cycles = ordering_cycles(f"{verified.get('stdout', '')}\n{verified.get('stderr', '')}")
        if cycles:
            result["failed"] = True
            result["cycles"] = cycles
            result["msg"] = (
                "systemd's boot ordering has a cycle; at boot it drops a start job to break it, "
                "so a unit on it would not start. Fix the After=/Before= of the units named: "
                + " | ".join(cycles)
            )

    def command(self, argv, task_vars):
        return self._execute_module(
            module_name="ansible.legacy.command", module_args={"argv": argv}, task_vars=task_vars
        )

    def offline(self, args, result, task_vars):
        """The task in a node image: its links set with systemctl, the rest left."""
        left = describe({k: args.get(k) for k in ("name", "daemon_reload", "state")})
        result.update(changed=False, links=[])
        for command in offline_commands(args):
            if self._task.check_mode:
                state = self.is_enabled(command[1], task_vars)
                if state == "not-found":
                    result["changed"] = True
                    result.setdefault("diff", {"prepared": ""})["prepared"] += (
                        f"would {command[0]} {command[1]} once this run installs it\n"
                    )
                elif offline_would_change(command, state):
                    result["changed"] = True
                continue
            done = self.command(["systemctl", *command], task_vars)
            if done.get("rc"):
                result["failed"] = True
                result["msg"] = (
                    f"systemctl {' '.join(command)} in the image: {(done.get('stderr') or done.get('stdout') or '').strip()}"
                )
                return result
            result["links"] += link_changes(done)
        result["changed"] = result["changed"] or bool(result["links"])
        if args.get("enabled") is True and not self._task.check_mode:
            self.check_cycles(result, task_vars)
        if left:
            result["msg"] = f"in a node image, left to its boot: {', '.join(left)}"
        return result
