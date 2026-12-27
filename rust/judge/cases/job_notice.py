"""job_notice: Slurm's MailProg on made-up jobs, over a Slack of the judge's own.

What a run leaves (its state file, the counts, the DM) is what the next one goes by, so a burst
of jobs is judged run by run: each case starts from the state so many runs left."""

import json

from judge import NOW, Case, held_by_another, unreadable
from slack_stub import Fault, World, message
from slurm_reply import record

JOB = {"SLURM_JOB_ID": "42", "SLURM_JOB_NAME": "train", "SLURM_JOB_STATE": "COMPLETED", "SLURM_JOB_RUN_TIME": "01:02:03", "SLURM_JOB_EXIT_CODE_MAX": "0", "SLURM_JOB_USER": "kim"}  # fmt: skip
CONFIG = {"token_file": "token", "members": {"kim": "U1", "lee": "lee@example.org"}, "email_domain": "example.org", "state_file": "{dir}/state/jobs.json", "coalesce_seconds": 600,
          "prefs_file": "prefs.json", "dm_metrics": "", "notify_medium": "slack"}  # fmt: skip
CALL = ("{dir}/c.json", "-s", "Slurm Job_id=42 Name=train Ended", "kim")
OPEN, REPLY = f"{NOW - 300}.000100", f"{NOW - 290}.000100"

# The lock file says who held it last, by its number.
MASKS = ((r"PID \d+", "PID N", "a process's own number"),)


def state(count, first=NOW - 300, replies=None, member="U1"):
    """The state COUNT earlier jobs of one window left."""
    rows = [f"`{i}` run: 완료, 5분 실행" for i in range(count)]
    entry = {
        "channel": "DU1",
        "ts": OPEN,
        "first": first,
        "lines": rows,
        **({"replies": replies} if replies is not None else {}),
    }
    return json.dumps(
        {
            member: entry,
            "_members": {
                "kim": {"id": "U1", "checked": NOW - 100},
                "lee": {"id": "U2", "checked": NOW - 86400},
            },
        }
    )


def world(faults=()):
    held = [
        message("**잡 알림**", ago=300, channel="DU1"),
        message("more", ago=290, channel="DU1", thread=300),
    ]
    return World(held, faults, users={"lee@example.org": "U2", "park@example.org": "U3"})


class Cases:
    def __init__(self):
        self.found = []

    def add(self, name, job=None, config=None, args=CALL, faults=(), files=None, env=None, **more):
        slack = world(faults)
        given = {
            "c.json": json.dumps({**CONFIG, **(config or {})}),
            "token": "xoxb-1\n",
            "now": str(NOW),
            **(files or {}),
        }
        variables = {k: v for k, v in {**JOB, **(job or {})}.items() if v is not None}
        self.found.append(Case(name=name, program="job_notice", args=args, server=slack, masks=MASKS, files={k: v for k, v in given.items() if v is not None},
                               env={**variables, **slack.env, "JUDGE_NOW": "{dir}/now", **(env or {})}, **more))  # fmt: skip


def lines(add):
    """What a notice says of a job."""
    for job_state in (
        "COMPLETED",
        "FAILED",
        "TIMEOUT",
        "OUT_OF_MEMORY",
        "PREEMPTED",
        "NODE_FAIL",
        "RUNNING",
        "BOOT_FAIL",
        "CANCELLED by 0",
        "STRANGE",
        "",
        None,
    ):
        for kind in ("END", None):
            add(
                f"state {job_state}, mail type {kind}",
                {"SLURM_JOB_STATE": job_state, "SLURM_JOB_MAIL_TYPE": kind},
            )
    for ran in (
        "00:00",
        "00:59",
        "1:00:00",
        "2-03:04:05",
        "2-",
        "-1:00",
        "x",
        "",
        "1:2:3:4",
        "٣:٠٠",
        "1_0:00",
        " 5:00 ",
        "INVALID",
        "-",
        "3-x",
        "x-3:00",
        "100-00:00:00",
        None,
    ):
        add(f"run time {ran!r}", {"SLURM_JOB_RUN_TIME": ran})
    for code in ("1", "137", "", " 0", None):
        add(f"exit code {code!r}", {"SLURM_JOB_EXIT_CODE_MAX": code})
    for name in (
        "<!channel> & <@U1>",
        "학습 *작업*",
        "a`b\\c",
        "",
        None,
        "x" * 5000,
        "a\nb\tc",
        ":tada: [x](y) _z_",
        "&lt;!here&gt;",
        "**x**",
        " lead",
    ):
        add(f"name {str(name)[:30]!r}", {"SLURM_JOB_NAME": name})
    add("no ID", {"SLURM_JOB_ID": None})
    add("nothing of a job", {k: None for k in JOB if k != "SLURM_JOB_USER"})
    add("Los Angeles", env={"TZ": "America/Los_Angeles"})


def whom(add):
    """Whom it tells, and whom not."""
    add("no user, a recipient", {"SLURM_JOB_USER": None})
    for who in (
        "kim@example.org",
        "kim@elsewhere.org",
        "",
        "@example.org",
        "lee@example.org",
        "kim@example.org@x",
    ):
        add(f"no user, for {who!r}", {"SLURM_JOB_USER": None}, args=(*CALL[:3], who))
    for login in ("lee", "park", "nobody", ""):
        add(f"user {login!r}", {"SLURM_JOB_USER": login})
        add(f"user {login!r}, no domain", {"SLURM_JOB_USER": login}, {"email_domain": ""})
    for text in (
        '{"muted": ["kim"]}',
        '{"muted": ["lee"]}',
        '{"muted": null}',
        "{}",
        "{",
        '{"muted": "a kim"}',
        '{"muted": "kim"}',
        '{"muted": {"kim": 1}}',
        '["kim"]',
        '"kim"',
    ):
        add(f"preferences {text}", files={"prefs.json": text})
    add("no preferences named", config={"prefs_file": ""}, files={"prefs.json": '{"muted": ["kim"]}'})
    for medium in ("slack", "none", "mail", ""):
        add(f"medium {medium!r}", config={"notify_medium": medium})
    cancelled = {"SLURM_JOB_STATE": "CANCELLED"}
    for name, jobs in (("under a rule", [(42, "cluster-rule-cancel gpu-idle")]), ("by a person", [(42, "a note")]), ("with no comment", [(42, "")]), ("in an array of another's", [(43, "cluster-rule-cancel x"), (42, "")]),
                       ("in an array", [(43, ""), (42, "cluster-rule-cancel x")]), ("and forgotten", []), ("with a mark run on", [(42, "cluster-rule-cancelled")])):  # fmt: skip
        reply = {"jobs": [record(number, "CANCELLED", admin_comment=mark) for number, mark in jobs]}
        add(
            f"cancelled {name}",
            cancelled,
            files={"slurm/jobs.json": json.dumps(reply)},
            env={"FIXTURES": "{dir}/slurm"},
        )
    add(
        "cancelled, Slurm down",
        cancelled,
        env={"FAKE_FAIL": "slurm_load_jobs error: Unable to contact slurm controller"},
    )
    add("cancelled, no ID", {**cancelled, "SLURM_JOB_ID": None}, env={"FAKE_FAIL": "x"})
    add(
        "cancelled, a broken answer",
        cancelled,
        files={"slurm/jobs.json": "{"},
        env={"FIXTURES": "{dir}/slurm"},
    )


def bursts(add):
    """Notices close together are one message, its thread the rest."""
    for count in (1, 14, 15, 16, 29, 30, 31, 45):
        for replies in (None, [], [REPLY], [REPLY, REPLY]):
            add(
                f"{count} jobs before, replies {replies and len(replies)}",
                files={"state/jobs.json": state(count, replies=replies)},
            )
    for age in (0, 599, 600, 601, 100000):
        add(f"a message {age} s old", files={"state/jobs.json": state(2, NOW - age)})
    add("another's message", files={"state/jobs.json": state(2, member="U9")})
    add("another's old message", files={"state/jobs.json": state(2, NOW - 5000, member="U9")})
    for text in (
        "",
        "{",
        "{}",
        '{"_members": {"kim": {"id": "U8", "checked": 1}}}',
        '{"_members": {"kim": {"id": "", "checked": %d}}}' % (NOW - 5),
        '{"U9": {"first": 1.5}}',
    ):
        add(f"state {text[:60]!r}", files={"state/jobs.json": text})
    add("a state that cannot be read", files={"state/jobs.json": unreadable})


def failures(add):
    counted = {"dm_metrics": "{dir}/dm.prom"}
    add("a dry run", config={"dry_run": True, **counted})
    add("a dry run beside an open message", config={"dry_run": True}, files={"state/jobs.json": state(15)})
    add("a dry run of a lookup", {"SLURM_JOB_USER": "lee"}, {"dry_run": True})
    add(
        "counted",
        config=counted,
        files={
            "dm.prom": 'slack_dm_messages_total{kind="job",result="sent",sender="job-notice"} 4\nother{} 1\n'
        },
    )
    add("counted and refused", config=counted, faults=[Fault("chat.postMessage", 0, error="is_archived")])
    add("counts another has for good", config=counted, **held_by_another("dm.prom.lock", 5))
    add("another has the open messages for good", **held_by_another("state/jobs.json.lock", 1000))
    add("counts whose lock anybody may open", config=counted, files={"dm.prom.lock": ""})
    add("counts that cannot be written", config={"dm_metrics": "{dir}/none/dm.prom"})
    for method in ("users.lookupByEmail", "conversations.open", "chat.postMessage"):
        for fault in ({"error": "invalid_auth"}, {"status": 500}, {"how": "gone"}):
            add(f"{method} fails: {fault}", {"SLURM_JOB_USER": "lee"}, faults=[Fault(method, 0, **fault)])
    for error in ("message_not_found", "edit_window_closed"):
        add(
            f"an edit refused: {error}",
            files={"state/jobs.json": state(2)},
            faults=[Fault("chat.update", 1, error=error)],
        )
        add(
            f"an edit of a reply refused: {error}",
            files={"state/jobs.json": state(16, replies=[REPLY])},
            faults=[Fault("chat.update", 2, error=error)],
        )
    add(
        "a reply refused",
        files={"state/jobs.json": state(15)},
        faults=[Fault("chat.postMessage", 0, error="msg_too_long")],
    )
    for token in ("", "\n", "  xoxb-2  \n\n"):
        add(f"token {token!r}", files={"token": token})
    add("no token named", config={"token_file": ""})
    add("a token file that is not there", config={"token_file": "none/token"})
    add("a token file that is a directory", config={"token_file": "{dir}"})
    add("a token that is no text", files={"token": b"xoxb-\xff"})
    add("no token where nobody is told", config={"token_file": "none/token", "notify_medium": "none"})
    for args in (
        (),
        ("{dir}/c.json",),
        ("{dir}/c.json", "-s", "x"),
        ("{dir}/c.json", "-t", "x", "kim"),
        ("{dir}/c.json", "-s", "x", "y", "lee"),
    ):
        add(f"called with {args}", {"SLURM_JOB_USER": None}, args=args)
    for name, text in (("none", None), ("broken", "{"), ("a list", "[]"), ("lacking", "{}")):
        add(f"config {name}", files={"c.json": text})
    for key, value in (
        ("members", []),
        ("coalesce_seconds", "600"),
        ("coalesce_seconds", True),
        ("dry_run", 1),
        ("extra", 1),
        ("_comment", "x"),
    ):
        add(f"config with {key} {value!r}", config={key: value})


def cases():
    found = Cases()
    for group in (lines, whom, bursts, failures):
        group(found.add)
    return found.found


BREAKS = [
    ("files", "            raise StillHeld(path, COUNT_WAIT, holder)\n", "            pass\n"),
    ("files", "COUNT_WAIT = 10", "COUNT_WAIT = 9"),
    ("job_notice", "SHOWN = 15", "SHOWN = 16"),
    ("job_notice", 'if code not in (None, "", "0"):', 'if code not in (None, "0"):'),
    ("job_notice", "* 86400 + sum(", "* 3600 + sum("),
    ("job_notice", "domain == email_domain", "True"),
    ("job_notice", 'now - open_["first"] < window', 'now - open_["first"] < 300'),
    ("job_notice", '>= cfg["coalesce_seconds"]', '> cfg["coalesce_seconds"]'),
    ("job_notice", "if len(thread) > len(posted):", "if thread and not posted:"),
    ("job_notice", 'log=False, thread_ts=open_["ts"])', "log=False)"),
    ("job_notice", "    if not tells:\n        return 0\n", ""),
    ("job_notice", "return isinstance(logins, list) and login in logins", "return login in (logins or [])"),
    ("job_notice", "        return 3\n", "        return 1\n"),
    ("job_notice", 'env.get("SLURM_JOB_USER") or recipient_login(', "recipient_login("),
    ("job_notice", 'return bool(job) and rule_cancelled(job.get("admin_comment"))', "return False"),
    ("job_notice", "            save()\n            raise", "            raise"),
    ("job_notice", "write_atomic(path, json.dumps(state), mode=0o600)", "write_atomic(path, json.dumps(state))"),
    ("job_notice", "            if writable:\n                write_atomic(path, json.dumps(state), mode=0o600)", "            pass"),
    ("files", 'left as it is and not written', 'left as it is'),
    ("job_notice", 'print(f"job-notice: {e}", file=sys.stderr)  # slurmctld', "pass  # slurmctld"),
    ("slack", 'self._count(kind, "failed")', "pass"),
]  # fmt: skip
