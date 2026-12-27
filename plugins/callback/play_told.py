"""play_told: what a run of ansible-playbook said, for the deploy that started it.

scripts/deepops/deploy.py previews what is behind and spares a playbook that changes nothing
(scripts/deepops/deploy_previews.py). A preview's recap alone does not say so: Ansible skips a
command under --check, a role leaves tasks out of one (`when: not ansible_check_mode`), and a
systemd that has to read its units again counts as no change. Each of these is written down
here as it happens, by Ansible's own word for it, never from a list; so are the words a play
ends with for the component record, and the recap.

Only where DEEPOPS_TOLD names a file: one JSON object a line.

    {"host": H, "unseen": why, "kind": K, "text": digest or null, "task": where}
        kind command: Ansible left it out of the preview; text, of what it would have run
        kind task: the role leaves it out; what it would do is not known
        kind reload: systemd has units to read again, and in a run: it has read them
    {"host": H, "record": what a play says to the component record at its end (its `play`)}
    {"end": {host: {ok, failures, unreachable, changed, skipped, rescued, ignored}}}   once, as the last line

No command and no value is in it, only digests: a command may hold a secret. ansible.cfg
loads this file (callback_plugins = ./plugins/callback); it needs no enabling.
"""

from __future__ import annotations

import hashlib
import json
import os
import re

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
name: play_told
type: notification
short_description: what a run said, for the deploy that started it
description:
  - Where DEEPOPS_TOLD names a file, writes there what a preview could not see, what each play
    records, and the recap.
"""

# "not in a preview"; a task that runs only in one has the name without the not.
RUN_ALONE = re.compile(r"\bnot\s+ansible_check_mode\b")
# They touch no host: what they would have said, the run says.
SPEAKS = {"assert", "fail", "debug", "set_fact", "warn", "meta", "pause"}


def short(action):
    return str(action).rpartition(".")[2]


def reasons(result):
    """What a CallbackTaskResult says, a hidden one (no_log) no more than why it was left out: its
    own answer is censored whole, and a skip in it would pass for nothing to see."""
    said = result.result
    if not any("censored" in one for one in (said, *(said.get("results") or ()))):
        return said
    kept = ("msg", "false_condition", "daemon_reload")
    try:
        whole = result._CallbackTaskResult__utr.as_result_dict()
        ones = [whole, *(whole.get("results") or ())]
        return {"results": [{k: str(one[k]) for k in kept if k in one} for one in ones]}
    except Exception:  # noqa: BLE001  (ansible-core's inside: another version keeps it elsewhere)
        return {"msg": "hidden: whether check mode left it out is not known"} if result.is_skipped() else {}


def unseen(action, said):
    """[(kind, why, the digest of what was not run or None)] for what a task of ACTION SAID."""
    out = []
    for one in [r for r in said.get("results") or () if isinstance(r, dict)] or [said]:
        if "check mode" in str(one.get("msg", "")):
            text = None
            if one.get("cmd"):
                text = hashlib.sha256(json.dumps([short(action), one["cmd"]]).encode()).hexdigest()[:16]
            out.append(("command" if text else "task", "a preview does not run it", text))
        elif RUN_ALONE.search(str(one.get("false_condition", ""))) and short(action) not in SPEAKS:
            out.append(("task", "the role leaves it out of a preview", None))
        if "systemd" in str(one.get("daemon_reload", "")):
            out.append(("reload", "systemd has units to read again", None))
    return out


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "notification"
    CALLBACK_NAME = "play_told"
    CALLBACK_NEEDS_ENABLED = False

    def __init__(self):
        super().__init__()
        self.path = os.environ.get("DEEPOPS_TOLD")
        self.disabled = not self.path

    def _write(self, **said):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(said, default=str) + "\n")

    def _told(self, result):
        task, host = result.task, result.host.get_name()
        where = f"{task.get_name()} ({(task.get_path() or '').rpartition('/roles/')[2]})"
        for kind, why, text in unseen(task.action, reasons(result)):
            self._write(host=host, unseen=why, kind=kind, text=text, task=where)
        if short(task.action) == "component_record" and result.result.get("play"):
            self._write(host=host, record=result.result["play"])

    def v2_runner_on_ok(self, result):
        self._told(result)

    def v2_runner_on_skipped(self, result):
        self._told(result)

    def v2_playbook_on_stats(self, stats):
        self._write(end={h: stats.summarize(h) for h in stats.processed})
