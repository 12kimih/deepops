"""job-notice: Slurm's MailProg, delivering job notices as Slack DMs instead of mail.

    job-notice CONFIG.json -s SUBJECT RECIPIENT

slurmctld runs MailProg as `MailProg -s SUBJECT RECIPIENT` (src/slurmctld/agent.c), so
the installed command passes CONFIG.json itself (roles/job_notice, cluster_tools_lib
command args).

Slurm calls it only for jobs that asked (--mail-type, or SBATCH_MAIL_TYPE in the
user's shell), once per event, with the job in its environment (SLURM_JOB_ID,
SLURM_JOB_NAME, SLURM_JOB_MAIL_TYPE, SLURM_JOB_STATE, SLURM_JOB_RUN_TIME,
SLURM_JOB_EXIT_CODE_MAX, SLURM_JOB_USER, ...). The notice goes to the job's own user
(SLURM_JOB_USER) alone, a Slack member through the roster's chat IDs
(cluster_tools.slack.member): --mail-user may name anyone, so it is never a recipient.
The job's name is shown as text (Slack's control characters escaped).

A person's notices close together become one message: within `coalesce_seconds` of
the first, each later one is added to it (chat.update), so a burst of jobs ending
is one DM, not hundreds. A message lists SHOWN jobs; the rest go in its thread, SHOWN a
reply, so none is ever dropped (a message is a record). Anyone may
turn them off without touching their jobs: a login listed under `muted` in the
preferences file gets none. A job the cluster cancelled under one of its rules, marked
so in its AdminComment (vocab.RULE_CANCEL_MARK), gets no notice here: the rule's own DM
told its owner (one fact, one notice). The mark is read from
slurmctld only for a cancelled job, and a read that fails sends the notice.

CONFIG: token_file, members {login: Slack ID or email}, email_domain, state_file,
coalesce_seconds, prefs_file (optional; {"muted": [login, ...]}), dry_run, notify_medium
(cluster_tools.notices: none, a cluster that tells no one, sends nothing).
Without a token it exits 0 and sends nothing: a notice is never worth a failed job. A
token file that cannot be read, and a notice that waited LOCK_WAIT for those before it, are
said in one line, with status 3.
"""

import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import config, notices, slurm
from .exits import NoAnswer
from .files import held, take_state, write_atomic
from .slack import Error as SlackError
from .slack import DmCounts, NotDelivered, Slack, escape, member
from .render import span
from .vocab import job_state_ko, rule_cancelled

# How long a notice waits for the ones before it (each holds the state while it speaks with
# Slack), in seconds. A burst of hundreds of jobs ending takes minutes at the rate Slack takes
# them; while Slack hangs, every job that ends would add a waiting process on the controller.
LOCK_WAIT = 600
SHOWN = 15  # jobs in a message: the first in the DM, each next SHOWN in a reply
USAGE = "usage: job-notice CONFIG.json -s SUBJECT RECIPIENT"


def recipient_login(recipient, email_domain):
    """The login a recipient names: a bare login, or <login>@<the site's domain>."""
    local, _, domain = recipient.partition("@")
    return local if not domain or domain == email_domain else ""


def seconds(text):
    """Slurm's elapsed time ([D-][HH:]MM:SS) in seconds, None when it is not one."""
    days, _, rest = (text or "").rpartition("-")
    try:
        fields = [int(f) for f in rest.split(":")]
        return (int(days) if days else 0) * 86400 + sum(f * 60**i for i, f in enumerate(reversed(fields)))
    except ValueError:
        return None


def line(env):
    """One job's line of a notice, from the job's environment: its ID and name, then its
    state and run time in the words of every Korean message (vocab.job_state_ko,
    render.span) and a failing exit code."""
    state = env.get("SLURM_JOB_STATE", "") or env.get("SLURM_JOB_MAIL_TYPE", "")
    head = f"`{escape(env.get('SLURM_JOB_ID', '?'))}` {escape(env.get('SLURM_JOB_NAME', ''))}".rstrip()
    ran = seconds(env.get("SLURM_JOB_RUN_TIME", ""))
    parts = [
        job_state_ko(state),
        f"{span(ran)} 실행" if ran is not None else env.get("SLURM_JOB_RUN_TIME", ""),
    ]
    code = env.get("SLURM_JOB_EXIT_CODE_MAX")
    if code not in (None, "", "0"):
        parts.append(f"종료 코드 {code}")
    rest = ", ".join(p for p in parts if p)
    return f"{head}: {rest}" if rest else head


def told_by_a_rule(env):
    """The job ENV names was cancelled by the cluster under a rule that told its owner
    (vocab.rule_cancelled on its AdminComment, which only an administrator may set);
    False for any other job, and when slurmctld cannot be read (the notice goes)."""
    if env.get("SLURM_JOB_STATE") != "CANCELLED" or not env.get("SLURM_JOB_ID"):
        return False
    try:
        job = slurm.with_id(env["SLURM_JOB_ID"], slurm.job_records(env["SLURM_JOB_ID"], slurm.run))
    except slurm.Error as e:
        print(
            f"job-notice: job {env['SLURM_JOB_ID']}: its AdminComment not read ({e}); notice sent",
            file=sys.stderr,
        )
        return False
    return bool(job) and rule_cancelled(job.get("admin_comment"))


def bullets(lines):
    return "\n".join(f"- {ln}" for ln in lines)


def render(lines):
    """The message for one or more notices: a bold title (no count: cluster_tools.cards'
    title rule), a bullet for each of the first SHOWN jobs, and how many more its thread
    lists (replies())."""
    more = f"\n나머지 {len(lines) - SHOWN}건: 스레드" if len(lines) > SHOWN else ""
    return f"**잡 알림**\n{bullets(lines[:SHOWN])}{more}"


def replies(lines):
    """The thread's replies of the message for LINES: every job past the first SHOWN, in
    order, SHOWN a reply."""
    rest = lines[SHOWN:]
    return [bullets(rest[i : i + SHOWN]) for i in range(0, len(rest), SHOWN)]


@contextmanager
def locked_state(path):
    """The open messages in PATH, held by this notice alone and written at the end. NoAnswer
    when another still holds them after LOCK_WAIT. Where they cannot be read the notice goes
    as a message of its own and the file stays as it is (files.take_state)."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with held(path, "job-notice", wait=LOCK_WAIT) as holder:
        if holder:
            raise NoAnswer(f"notice not sent: {path} is still held after {LOCK_WAIT} s by {holder}")
        state, writable = take_state(path, "job-notice", "the notice is a message of its own")

        def save():
            if writable:
                write_atomic(path, json.dumps(state), mode=0o600)

        try:
            yield state
        except SlackError:
            # What Slack refused (the reply under a message it had just taken) is in the
            # state's lines: the next job's notice brings it, where a state not written
            # lost the job.
            save()
            raise
        save()


def dm(slack, slack_id, text, **kw):
    """slack.dm, and a dry run's (printed, not sent: NotDelivered) as a placeholder, so a
    preview still shows how the job's next line joins the open message. Nothing acts on
    a job notice: it is no rule's notice."""
    try:
        return slack.dm(slack_id, text, **kw)
    except NotDelivered as e:
        if e.code != "dry_run":
            raise
        return slack.dm_channel(slack_id), "dry-run"


def deliver(slack, state, slack_id, login, text_line, now, window):
    """Post a new message, or add to the person's open one; returns the state entry."""
    open_ = state.get(slack_id)
    if open_ and now - open_["first"] < window:
        open_["lines"].append(text_line)
        slack.update(open_["channel"], open_["ts"], render(open_["lines"]))
        thread, posted = replies(open_["lines"]), open_.setdefault("replies", [])
        if len(thread) > len(posted):
            _, ts = dm(slack, slack_id, thread[-1], kind="job", login=login, log=False, thread_ts=open_["ts"])
            posted.append(ts)
        elif thread:
            slack.update(open_["channel"], posted[-1], thread[-1])
        return open_
    # A job's start and end are the person's own business: in the journal, not logged
    # for the administrators.
    channel, ts = dm(slack, slack_id, render([text_line]), kind="job", login=login, log=False)
    state[slack_id] = {"channel": channel, "ts": ts, "first": now, "lines": [text_line]}
    return state[slack_id]


def muted(cfg, login):
    path = cfg.get("prefs_file")
    if not path:
        return False
    try:
        prefs = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return False
    # A list alone: in a text, a login would be found inside another's.
    logins = prefs.get("muted") if isinstance(prefs, dict) else None
    return isinstance(logins, list) and login in logins


CONFIG_KEYS = {"token_file": str, "members": dict, "email_domain": str, "state_file": str,
               "coalesce_seconds": int, "prefs_file": str}  # fmt: skip
# dm_metrics: the textfile its DMs are counted in (cluster_tools.slack.DmCounts); none,
# not counted. Optional: a config written before it still loads.
# notify_medium: whether the cluster tells a person anything (cluster_tools.notices); none
# sends nothing.
CONFIG_OPTIONAL = {"dry_run": bool, "dm_metrics": str, "notify_medium": str}


def load_config(path):
    """The config roles/job_notice writes (cluster_tools.config)."""
    return config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)


def main(argv=None, env=None, now=None):
    args = (sys.argv if argv is None else argv)[1:]
    env = os.environ if env is None else env
    if len(args) < 4 or args[1] != "-s":
        print(USAGE, file=sys.stderr)
        return 2
    try:
        cfg = load_config(args[0])
        tells = notices.tells(notices.channel(cfg.get("notify_medium", notices.SLACK), where=args[0]))
    except config.ConfigError as e:
        print(f"job-notice: {e}", file=sys.stderr)
        return 2
    if not tells:
        return 0
    try:
        token = Path(cfg["token_file"]).read_text().strip() if cfg["token_file"] else ""
    except (OSError, ValueError) as e:
        print(f"job-notice: {cfg['token_file']}: {getattr(e, 'strerror', None) or e}", file=sys.stderr)
        return 3
    # The job's own user: --mail-user (the recipient argument) may name anyone.
    login = env.get("SLURM_JOB_USER") or recipient_login(args[-1], cfg.get("email_domain", ""))
    if not token or not login or muted(cfg, login) or told_by_a_rule(env):
        return 0
    counts = DmCounts(cfg["dm_metrics"], "job-notice") if cfg.get("dm_metrics") else None
    slack = Slack(token, dry_run=cfg.get("dry_run", False), counts=counts, tells=tells)
    now = time.time() if now is None else now
    try:
        with locked_state(cfg["state_file"]) as state:
            # Each person's open message ends with the window; "_members", the Slack ID
            # cache, keeps its entries for their own lifetime (slack.member).
            for key in [
                k
                for k, v in state.items()
                if not k.startswith("_") and now - v.get("first", 0) >= cfg["coalesce_seconds"]
            ]:
                del state[key]
            cache = state.setdefault("_members", {})
            slack_id = member(slack, login, cfg.get("members", {}), cfg.get("email_domain", ""), cache)
            if slack_id:
                deliver(slack, state, slack_id, login, line(env), now, cfg["coalesce_seconds"])
    except SlackError as e:
        print(f"job-notice: {e}", file=sys.stderr)  # slurmctld logs it; the job is unaffected
    except NoAnswer as e:
        print(f"job-notice: {e}", file=sys.stderr)
        return e.status
    return 0


if __name__ == "__main__":
    sys.exit(main())
