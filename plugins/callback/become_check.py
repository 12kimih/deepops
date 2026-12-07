"""become_check: the sudo password given to a run is proven on one host first.

`-K` asks for one password and every host of the first play tries it at once: one typo
is one failed login per host, and an account directory that locks an account after a
few failures locks the administrator out. Before a play's first task this tries the
password once, on one of the play's hosts, and stops the run when that host refuses it.

How: a throwaway play through Ansible's own connection and sudo plugins, so the password
goes where a task's would (sudo's standard input on that host) and nowhere else, and the
answer is a managed host's, not this machine's, whose accounts may be other ones. The
host is first asked, without the password, whether sudo wants one there (`sudo -k -n`);
where it does not (NOPASSWD, root) or the host is unreachable, the play's other hosts are
asked together and the first that wants one tries it. `sudo -k` with a command neither
reads nor writes the cached login (sudo(8)). The password is tried once in a run, and
only a refused password stops it: no answer, or any other failure, is left to the run.

Looked at: hosts of plays that become through sudo over a connection that is not local,
with no password of their own (ansible_become_password). --check is proven too, since it
sends the password as a real run does. Ad-hoc commands are covered as well.

ansible.cfg loads this file (callback_plugins = ./plugins/callback); it needs no enabling.
"""

from __future__ import annotations

import signal

from ansible import constants as C
from ansible.executor.task_queue_manager import TaskQueueManager
from ansible.playbook.play import Play
from ansible.plugins.callback import CallbackBase
from ansible.plugins.loader import become_loader
from ansible.template import Templar, trust_as_template
from ansible.utils.display import Display

DOCUMENTATION = """
name: become_check
type: aggregate
short_description: the sudo password given to a run is proven on one host first
description:
  - Before a play's first task, a password given with -K is tried once, on one host of
    the play; the run stops when that host refuses it.
"""

display = Display()
LOCAL = ("local", "ansible.builtin.local")
SUDO = ("sudo", "ansible.builtin.sudo")
# The variables that give a host a password of its own (ansible's sudo become plugin).
OWN_PASSWORD = ("ansible_become_password", "ansible_become_pass", "ansible_sudo_pass")
# What a play says of how its hosts are reached; the throwaway play says the same.
REACHED_BY = ("remote_user", "port", "connection", "become_user", "become_method", "become_exe")


def has_become(play):
    """Whether the play, or a task it names statically, becomes another account."""

    def blocks(items):
        for item in items:
            if hasattr(item, "block"):
                yield from blocks([*item.block, *item.rescue, *item.always])
            else:
                yield item

    return bool(play.become) or any(task.become for task in blocks(play.compile()))


class Answers(CallbackBase):
    """What each host answered, for a play nobody else is shown."""

    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "become_check_answers"

    def __init__(self):
        super().__init__()
        self.ran = {}

    def _keep(self, result, **kwargs):
        self.ran[result.host.get_name()] = result.result

    v2_runner_on_ok = v2_runner_on_failed = _keep


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "become_check"
    CALLBACK_NEEDS_ENABLED = False

    def __init__(self):
        super().__init__()
        self._passwords = None
        self._asked = set()  # hosts asked whether sudo wants a password
        self._tried = False  # the password was sent to a host: never again

    def set_play_context(self, play_context):
        self._passwords = {"conn_pass": play_context.password, "become_pass": play_context.become_pass}

    def v2_playbook_on_play_start(self, play):
        if self._tried or not (self._passwords or {}).get("become_pass"):
            return
        refused = None
        try:
            refused = self._prove(play)
        except Exception as e:  # nothing learned: the run itself says what is wrong
            display.warning(f"The sudo password was not tried on one host first ({type(e).__name__}).")
        if refused:
            display.error(
                f"{refused} refused the sudo password: it was mistyped, or the account is locked after"
                " earlier failures. It was tried once, there, and on no other host; this play did"
                " not run. Run again with the right password."
            )
            # Raised past the callback dispatcher, which turns an Exception into a warning.
            raise SystemExit(4)

    def _prove(self, play):
        """The host that refused the password, or None."""
        if not has_become(play):
            return None
        sudo = {h: how for h, how in self._hosts(play) if h not in self._asked}
        hosts = list(sudo)
        for some in (hosts[:1], hosts[1:]):  # one host; the others only when it cannot tell
            self._asked.update(some)
            # sudo's own refusals exit 1; 0 is a host that wants no password.
            wants = self._run(
                play, {h: f"{sudo[h]['exe']} -k -n -u {sudo[h]['user']} /bin/sh -c true" for h in some}
            )
            asks = [h for h in some if wants.get(h, {}).get("rc") == 1]
            if asks:
                self._tried = True
                host = asks[0]
                answer = self._run(
                    play, {host: "true"}, {"ansible_become_flags": f"{sudo[host]['flags']} -k"}
                )
                return host if "Incorrect sudo password" in str(answer.get(host, {}).get("msg", "")) else None
        return None

    def _hosts(self, play):
        """(host, its sudo settings) of each host of this play (of its batch) the
        password would be sent to."""
        become_loader.get("sudo", class_only=True)  # its options' defaults, not loaded for ad-hoc commands
        manager = play.get_variable_manager()
        for host in manager._inventory.get_hosts(play.hosts, order=play.order):
            hostvars = manager.get_vars(play=play, host=host)
            templar = Templar(loader=play.get_loader(), variables=hostvars)

            def setting(variables, keyword):
                named = next((hostvars[v] for v in variables if v in hostvars), None)
                return templar.template(named if named is not None else getattr(play, keyword))

            if (
                setting(["ansible_connection"], "connection") in LOCAL
                or (setting(["ansible_become_method"], "become_method") or C.DEFAULT_BECOME_METHOD)
                not in SUDO
                or any(name in hostvars for name in OWN_PASSWORD)
            ):
                continue
            yield (
                host.get_name(),
                {
                    name: setting([f"ansible_become_{name}", f"ansible_sudo_{name}"], f"become_{name}")
                    or C.config.get_config_value(f"become_{name}", plugin_type="become", plugin_name="sudo")
                    for name in ("exe", "user", "flags")
                },
            )

    def _run(self, play, commands, become=None):
        """{host: result} of each host's command ({host: command}); BECOME, variables
        for it, runs it through sudo with the password."""
        if not commands:
            return {}
        # Variables, not keywords: an inventory's ansible_become is stronger than those.
        variables = {
            "ansible_become": become is not None,
            "become_check_commands": commands,
            **(become or {}),
        }
        data = {
            "name": "become_check",
            "hosts": list(commands),
            "gather_facts": False,
            "strategy": "ansible.builtin.linear",
            "vars": {k: v for k, v in play.vars.items() if k.startswith("ansible_")},
            "tasks": [
                {
                    "name": "Ask sudo on one host before the run does on all",
                    "ansible.builtin.raw": trust_as_template(
                        "{{ become_check_commands[inventory_hostname] }}"
                    ),
                    "check_mode": False,
                    "tags": ["always"],
                    "vars": variables,
                }
            ],
            **{k: getattr(play, k) for k in REACHED_BY if getattr(play, k) is not None},
        }
        manager, loader = play.get_variable_manager(), play.get_loader()
        answers = Answers()
        answers._init_callback_methods()
        handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        tqm = TaskQueueManager(manager._inventory, manager, loader, self._passwords, forks=C.DEFAULT_FORKS)
        try:
            tqm._callback_plugins = [answers]
            tqm._start_at_done = True  # --start-at-task names a task of the run, not this one
            tqm.run(Play.load(data, variable_manager=manager, loader=loader))
        finally:
            tqm.cleanup()
            for number, handler in handlers.items():
                signal.signal(number, handler)
        return answers.ran
