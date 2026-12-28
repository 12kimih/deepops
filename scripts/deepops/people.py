#!/usr/bin/env python3
"""Read and edit the people roster with the rules the deploy uses.

The roster (people.yml beside the inventory) is the one record of who has an account
and what they hold; the deploy applies it. Each routine account task is one command
here: it changes the roster, keeping its comments and order, writes nothing unless the
result passes check, and changes nothing when the person already is as asked.

With --apply that one command does all of it, from the clone deploys run from: the change
is committed and pushed, the clone's config moved to it, what it puts behind deployed, the
person checked on every host, and a new person's first password made and shown once
(scripts/deepops/roster_apply.py). apply LOGIN finishes one that stopped half way. Without
--apply only the file changes, and the commands that apply it are printed.

Usage (from the deepops directory; every command takes --file ROSTER, by default
config/people.yml, or people.yml in DEEPOPS_CONFIG_DIR):
  uv run scripts/deepops/people.py check [FILE ...]      # config.example and config rosters
  uv run scripts/deepops/people.py show LOGIN
  uv run scripts/deepops/people.py list [--role R] [--account A] [--qos Q] [--status S]
  uv run scripts/deepops/people.py add LOGIN [--account TEAM] [--name NAME] [--slack ID] [--hosts H,...] --apply
  uv run scripts/deepops/people.py apply LOGIN
  uv run scripts/deepops/people.py leave LOGIN [--on YYYY-MM-DD | --cancel]
  uv run scripts/deepops/people.py purge LOGIN
  uv run scripts/deepops/people.py account LOGIN [--add A] [--remove A] [--default A]
  uv run scripts/deepops/people.py role LOGIN [--grant ROLE] [--revoke ROLE]
  uv run scripts/deepops/people.py qos LOGIN (--grant Q | --revoke Q) [--account A]
  uv run scripts/deepops/people.py quota-exception grant LOGIN --path P --factor F
      (--days N | --until YYYY-MM-DD) --reason TEXT
  uv run scripts/deepops/people.py quota-exception revoke LOGIN [--path P]
  uv run scripts/deepops/people.py quota-exception list
  uv run scripts/deepops/people.py import --passwd FILE --group FILE --groups OUT
      [--uid-min N] [--uid-max N] [--home-root DIR] [--shell PATH] > people-draft.yml

A person's life in the roster:
  add      gives the next free UID (after the roster's, never a system account's) and an
           account declared in the Slurm accounting file (slurm_accounting_file; none
           needed where the roster's member_accounts give every member theirs).
  leave    --on DAY sets their last day: from the next day no jobs and no roles; login
           lasts people_leave_grace_days (14) more, to take their files away. Without
           --on they leave now (`status: left`: the account locked, nothing held).
           --cancel takes a last day back.
  purge    once their login has stopped, leaves nothing of them: the deploy removes the
           account, its directory entry and own group and their Slurm user;
           playbooks/utilities/people-purge.yml their files, mail spool, crontab and
           lingering on every host. The entry keeps uid, gid and the day they left, so
           neither number is given again.
  account, role, qos and quota-exception change what a member holds. qos grants a
           QoS beyond their account's (a PI's priority QoS) as their own association's
           QoS list; without --account it is the account others hold that QoS in.

The rules live in plugins/filter/people.py (check, and the roster_* editors the cluster
bot uses too), which the playbooks apply through the people_check filter, so a roster
that passes here is one the deploy accepts. check also holds the disk quota exceptions
(disk_quota_exceptions) to the config's disk_quota_exception_bounds (roles/disk_quota's,
as the deploy does), and names each one past its end, for its entry to go (a note: it
fails nothing).

import drafts a roster from a host's live accounts, for a site moving onto deepops:
`getent passwd` and `getent group` saved to files (either may be -, standard input),
each account of a UID from --uid-min to --uid-max (people_uid_min and people_uid_max,
roles/people_defaults) as it is: its uid, its own group's gid where that is not the uid,
its shell where it is not --shell, its comment as the name. The groups its people share
go to --groups as directory_groups (each GID and its members), for the site's group_vars.
What neither can say (a shared primary group, the OS's groups, a home outside
--home-root) ends the draft as comments, and a summary goes to standard error. It reads no password field and
writes no hash. The draft is a start to review, never a config.
"""

import argparse
import datetime
import importlib.util
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import plugin_modules  # noqa: E402
import roster_apply  # noqa: E402
import settings  # noqa: E402
import yaml_load  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(os.environ.get("DEEPOPS_CONFIG_DIR", ROOT / "config"))
spec = importlib.util.spec_from_file_location("people_filter", ROOT / "plugins" / "filter" / "people.py")
people = importlib.util.module_from_spec(spec)
spec.loader.exec_module(people)

# What applies any edit: every component the roster's change puts behind (who is in it is
# one, roster; who holds a role is each reader's own), the playbooks run and recorded.
APPLY = ("uv run scripts/deepops/deploy.py --list", "uv run scripts/deepops/deploy.py")
PURGE = "uv run ansible-playbook -K playbooks/utilities/people-purge.yml"


def site_settings(config, name, default=None):
    """Setting NAME as CONFIG's group_vars give it (all, then slurm-cluster), or
    DEFAULT."""
    value = default
    for group in ("all", "slurm-cluster"):
        for path in settings.entity_files(config, "group_vars", group):
            value = (yaml_load.load_config(path.read_text()) or {}).get(name, value)
    return value


def role_defaults(role):
    return yaml_load.load((ROOT / "roles" / role / "defaults" / "main.yml").read_text()) or {}


NAMED = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def site_number(config, value, what, seen=()):
    """VALUE as a whole number, one that only names another setting ("{{
    cluster_docker_group_gid }}") read as that one: the site's group_vars, else the
    defaults of roles/people_defaults and roles/deploy_defaults. Anything else stops the
    tool, naming WHAT."""
    named = NAMED.fullmatch(str(value).strip())
    if named and named.group(1) not in seen:
        default = {**role_defaults("deploy_defaults"), **role_defaults("people_defaults")}.get(named.group(1))
        return site_number(
            config, site_settings(config, named.group(1), default), what, (*seen, named.group(1))
        )
    try:
        return int(value)
    except (TypeError, ValueError):
        raise SystemExit(f"{what}: {value!r} is no number this tool can read") from None


def setting_days(config, name):
    """Setting NAME (a number of days) as the site has it (site_number)."""
    return site_number(config, "{{ %s }}" % name, name)


def merged(declared, ids):
    """DECLARED with each entry's numbers from IDS (the role's combine, recursive)."""
    return {name: {**(declared.get(name) or {}), **(ids.get(name) or {})} for name in {*declared, *ids}}


def system_ids(config=CONFIG, shared=()):
    """The UIDs and GIDs of the service accounts and their groups (roles/system_accounts,
    people_reserved_ids), with the numbers CONFIG gives them (system_account_ids,
    system_group_ids), and those of the cluster groups in SHARED."""
    data = role_defaults("system_accounts")
    accounts = merged(data["system_accounts_declared"], site_settings(config, "system_account_ids", {}) or {})
    groups = merged(data["system_groups_declared"], site_settings(config, "system_group_ids", {}) or {})
    return set(people.people_reserved_ids(accounts, groups, shared))


def reserved_ids(config=CONFIG):
    """What no person in CONFIG's roster may be numbered as: system_ids and the site's
    cluster groups (directory_groups)."""
    groups = site_settings(config, "directory_groups", []) or []
    return system_ids(config, [{**g, "gid": site_number(config, g.get("gid"), f"directory_groups {g.get('name')} gid")}
                               for g in groups])  # fmt: skip


def exception_bounds(config=CONFIG):
    """disk_quota_exception_bounds as CONFIG's group_vars give it, else roles/disk_quota's
    default: the caps the deploy holds disk_quota_exceptions to."""
    default = role_defaults("disk_quota")["disk_quota_exception_bounds"]
    return site_settings(config, "disk_quota_exception_bounds", default)


def people_defaults():
    """roles/people_defaults' settings: the person range and the home root and shell."""
    return role_defaults("people_defaults")


def read_input(name):
    """The text of file NAME, or of standard input for -."""
    return sys.stdin.read() if name == "-" else Path(name).read_text(errors="replace")


def accounting_file(config):
    """The site's accounting file (slurm_accounting_file in CONFIG's group_vars, rendered
    as Ansible does with CONFIG as inventory_dir), or None when the site manages none."""
    import jinja2

    value = site_settings(config, "slurm_accounting_file", "")
    if not value:
        return None
    rendered = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(value)  # noqa: S701
    return Path(rendered.render(inventory_dir=str(config)))


def accounting(config):
    """The site's accounting file as read (its qos and accounts), or None where the site names
    none. One it names and does not have is refused: read as none, every account and QoS an
    edit names passed unchecked (2026-12-26)."""
    path = accounting_file(config)
    if path is None:
        return None
    if not path.is_file():
        raise SystemExit(f"slurm_accounting_file names {path}, which is no file")
    return yaml_load.load(path.read_text()) or {}


def in_order(v, spec):
    """V (a person_view) with its accounts and QoS as every list has the site's (SPEC, its
    accounting file: slurm_accounts_shown and slurm_qos_shown in roles/slurm_paths)."""
    if spec is None or not v["accounts"]:
        return v
    by_priority = plugin_modules.load("plugins/filter/accounts.py").qos_by_priority
    shown, listed = by_priority(spec.get("qos") or {}), list(spec.get("accounts") or {})

    def by(names):
        return lambda name: (names.index(name) if name in names else len(names), name)

    accounts = {}
    for name in sorted(v["accounts"], key=by(listed)):
        a = v["accounts"][name]
        accounts[name] = {**a, "qos": a["qos"] and sorted(a["qos"], key=by(shown)),
                          "extra_qos": sorted(a["extra_qos"], key=by(shown))}  # fmt: skip
    return {**v, "accounts": accounts}


def say_apply():
    """Print the commands that apply an edit: what it puts behind first, then the deploy."""
    print("Apply it (see what it puts behind, then deploy):")
    for line in APPLY:
        print(f"  {line}")


def edit(path, change):
    """Write CHANGE(text) to PATH, the roster's new text or a result holding it as its
    text (people.Added); a refusal is printed and nothing is written. The result, None
    when refused; False when it changes nothing."""
    try:
        before = path.read_text()
        result = change(before)
    except people.EditError as e:
        for line in str(e).splitlines():
            print(f"{path}: {line}", file=sys.stderr)
        return None
    text = result if isinstance(result, str) else result.text
    if text == before:
        return False
    path.write_text(text)
    return result


def edited(path, result, done):
    """The exit status of an edit (edit's RESULT), saying DONE and how to apply it."""
    if result is None:
        return 1
    if result is False:
        print(f"no change: {done}")
        return 0
    print(done)
    return 0


def roster(path):
    return yaml_load.load(path.read_text()) or {}


# --- subcommands -------------------------------------------------------------------


def cmd_check(args):
    files = args.files or default_files()
    if not files:
        print("no roster to check: pass FILE, or create config.example/people.yml", file=sys.stderr)
        return 1
    failed, d = False, people_defaults()
    for path in files:
        # The numbers of the configuration the roster is in.
        roster = yaml_load.load(path.read_text())
        problems = people.check(roster, int(d["people_uid_min"]), int(d["people_uid_max"]),
                                reserved_ids(path.parent), exception_bounds(path.parent))  # fmt: skip
        for problem in problems:
            print(f"{path}: {problem}", file=sys.stderr)
        for e in people.people_quota_exceptions_expired(
            (roster or {}).get("people") if isinstance(roster, dict) else {}
        ):
            print(f"{path}: note: people.{e['login']}.disk_quota_exceptions[{e['filesystem']}] ended on"
                  f" {e['until']}: remove it", file=sys.stderr)  # fmt: skip
        failed |= bool(problems)
    return 1 if failed else 0


def cmd_add(args):
    path = args.file
    spec = accounting(path.parent)
    declared = None if spec is None else (spec.get("accounts") or {})
    done = edit(path, lambda t: people.roster_add(t, args.login, args.account, args.name, args.slack,
                                                   reserved_ids(path.parent), declared, own=dict(args.set),
                                                   hosts=args.hosts))  # fmt: skip
    if done is None:
        return 1
    what = f"account {args.account}" if args.account else "the members' accounts"
    if not args.apply and (command := password_command(path.parent)):
        args.then += ["Then their first password, shown once, on the directory's server:",
                      f"  sudo {Path(command).name} {args.login}"]  # fmt: skip
    return edited(path, done, f"added {args.login} (uid {done.uid}, {what})")


def cmd_leave(args):
    path = args.file
    if args.cancel:
        result = edit(path, lambda t: people.roster_stay(t, args.login))
        return edited(path, result, f"{args.login} stays: no last day")
    result = edit(path, lambda t: people.roster_leave(t, args.login, args.on))
    if args.on:
        grace = setting_days(path.parent, "people_leave_grace_days")
        stops = datetime.date.fromisoformat(args.on) + datetime.timedelta(days=grace) if result else None
        done = f"{args.login} ends on {args.on}: no jobs from the next day, login until {stops}"
    else:
        done = f"{args.login} has left: account locked, nothing held (the UID stays reserved)"
    return edited(path, result, done)


def cmd_purge(args):
    path = args.file
    grace = setting_days(path.parent, "people_leave_grace_days")
    result = edit(path, lambda t: people.roster_purge(t, args.login, grace))
    status = edited(path, result, f"{args.login} is purged: the entry keeps uid, gid and the day alone")
    if result:
        due = people.people_purge_due(
            roster(path)["people"], setting_days(path.parent, "people_leave_keep_days")
        )
        args.then += ["Then their files and traces on each host (the preview lists what goes; the run",
                      "needs every login due named):",
                      f"  {PURGE} --check",
                      f"  {PURGE} -e people_purge_confirm={','.join(sorted(due))}"]  # fmt: skip
    return status


def cmd_account(args):
    path = args.file
    if not (args.add or args.remove or args.default):
        print("account: name what changes: --add, --remove or --default", file=sys.stderr)
        return 2
    spec = accounting(path.parent)
    declared = None if spec is None else (spec.get("accounts") or {})
    result = edit(
        path, lambda t: people.roster_accounts(t, args.login, args.add, args.remove, args.default, declared)
    )
    parts = [f"+{a}" for a in args.add] + [f"-{a}" for a in args.remove]
    parts += [f"default {args.default}"] if args.default else []
    return edited(path, result, f"{args.login}'s accounts: {', '.join(parts)}")


def cmd_role(args):
    path = args.file
    if not (args.grant or args.revoke):
        print("role: name what changes: --grant or --revoke", file=sys.stderr)
        return 2
    result = edit(path, lambda t: people.roster_roles(t, args.login, args.grant, args.revoke))
    parts = [f"+{r}" for r in args.grant] + [f"-{r}" for r in args.revoke]
    return edited(path, result, f"{args.login}'s roles: {', '.join(parts)}")


def cmd_qos(args):
    path = args.file
    spec = accounting(path.parent)
    qos_of = None if spec is None else people.account_qos(spec)
    by_priority = plugin_modules.load("plugins/filter/accounts.py").qos_by_priority
    declared = None if spec is None else by_priority(spec.get("qos") or {})
    qos, grant = args.grant or args.revoke, bool(args.grant)

    def change(text):
        account = args.account or people.qos_account(text, args.login, qos, grant, qos_of)
        change.account = account
        return people.roster_qos(text, args.login, qos, account, grant, qos_of, declared)

    result = edit(path, change)
    where = getattr(change, "account", args.account)
    done = f"{args.login} {'holds' if grant else 'no longer holds'} QoS {qos} in account {where}"
    return edited(path, result, done)


def cmd_quota_grant(args):
    path = args.file
    if (args.days is None) == (args.until is None):
        print("quota-exception grant: give one of --days and --until", file=sys.stderr)
        return 2
    until = args.until or (datetime.date.today() + datetime.timedelta(days=args.days)).isoformat()
    # The roster as written is held to the site's caps, as check and the deploy hold it.
    caps = exception_bounds(path.parent)
    result = edit(path, lambda t: people.roster_quota_exception(t, args.login, args.path, args.factor, until,
                                                                 args.reason, caps=caps))  # fmt: skip
    done = f"{args.login} may hold {args.factor} times their quota on {args.path} until {until}"
    return edited(path, result, done)


def cmd_quota_revoke(args):
    path = args.file
    result = edit(path, lambda t: people.roster_quota_exception(t, args.login, args.path, revoke=True))
    done = f"{args.login}'s quota exception{' on ' + args.path if args.path else 's'} taken away"
    return edited(path, result, done)


def cmd_quota_list(args):
    rows = people.people_quota_exceptions(roster(args.file).get("people"))
    if not rows:
        print("no quota exceptions")
        return 0
    for e in rows:
        left = (
            "?" if e["days_left"] is None else ("ended" if e["days_left"] < 0 else f"{e['days_left']}d left")
        )
        print(f"{e['login']:<16} {e.get('path')!s:<16} x{e.get('factor')!s:<5} until {e['until']} ({left})"
              f"  {e.get('reason') or ''}")  # fmt: skip
    return 0


def view(path, login):
    doc = roster(path)
    spec = accounting(path.parent)
    grace = setting_days(path.parent, "people_leave_grace_days")
    qos_of = None if spec is None else people.account_qos(spec)
    return in_order(people.person_view(doc, login, grace_days=grace, qos_of=qos_of), spec)


def describe(v):
    """A person_view as the lines show prints."""
    status = v["status"]
    if v["ends"]:
        status += f" (last day {v['ends']}" + (
            f", login until {v['login_expires']})" if v["login_expires"] else ")"
        )
    lines = [f"{v['login']}  uid {v['uid']}" + (f", gid {v['gid']}" if v["gid"] != v["uid"] else "")
             + (f"  {v['name']}" if v["name"] else ""), f"  status:   {status}",
             f"  roles:    {', '.join(v['roles']) or '-'}"]  # fmt: skip
    if v["accounts"]:
        lines.append("  accounts:")
        for name, a in v["accounts"].items():
            qos = "?" if a["qos"] is None else ", ".join(a["qos"]) or "-"
            extra = f"  (beyond the account's: {', '.join(a['extra_qos'])})" if a["extra_qos"] else ""
            mark = " (default)" if name == v["default_account"] and len(v["accounts"]) > 1 else ""
            options = "".join(f", {k} {val}" for k, val in sorted(a["options"].items()))
            lines.append(f"    {name}{mark}: QoS {qos}{options}{extra}")
    else:
        lines.append("  accounts: -")
    if v["projects"]:
        lines.append(f"  projects: {', '.join(f'{n} ({r})' for n, r in sorted(v['projects'].items()))}")
    for mount, lim in sorted(v["disk_quota"].items()):
        lines.append(f"  disk quota {mount}: {', '.join(f'{k} {val}' for k, val in lim.items())}")
    for e in v["quota_exceptions"]:
        left = "" if e["days_left"] is None else f", {e['days_left']}d left"
        lines.append(f"  quota exception {e.get('path')}: x{e.get('factor')} until {e['until']}{left}"
                     f" ({e.get('reason') or 'no reason'})")  # fmt: skip
    return lines


def password_command(config):
    """The program that gives a person of deepops' own directory a password, on its server;
    None on a cluster without one."""
    if site_settings(config, "directory_service") != "ldap":
        return None
    return yaml_load.load((ROOT / "roles/ldap_server/vars/main.yml").read_text())[
        "ldap_server_password_command"
    ]


def may_log_in(config, login):
    entry = (roster(config / roster_apply.ROSTER).get("people") or {}).get(login)
    return entry is not None and login in people.people_active({login: entry})


def cmd_requests(args):
    import account_requests

    config = args.file.parent
    default = role_defaults("deploy_defaults")["cluster_account_requests"]
    rule = site_settings(config, "cluster_account_requests", default)
    return account_requests.operator(rule, config, args.apply_them)


def cmd_apply(args):
    config = args.file.parent
    if args.login not in (roster(args.file).get("people") or {}):
        # Pushed and not here yet: the config moves first, and the check names a login nobody has.
        print(f"{args.login} is not in {args.file} yet: taking the config's newest", file=sys.stderr)
    return finish(args, config, None)


def finish(args, config, commit):
    status = roster_apply.finish(config, args.login, commit, lambda: may_log_in(config, args.login),
                                 password_command(config), key=getattr(args, "key", None))  # fmt: skip
    if status == 0:
        for line in args.then:
            print(line)
    return status


def applied(args):
    """The edit ARGS name, made on the origin's roster and carried all the way."""
    config = args.file.parent

    def change(path):
        args.then = []
        return args.func(argparse.Namespace(**{**vars(args), "file": path, "then": args.then}))

    try:
        status, commit = roster_apply.publish(config, change, args.message(args), record=bool(args.request))
    except roster_apply.Stopped as why:
        print(f"stopped: {why}", file=sys.stderr)
        return 1
    return status or finish(args, config, commit)


def cmd_show(args):
    try:
        v = view(args.file, args.login)
    except people.EditError as e:
        print(f"{args.file}: {e}", file=sys.stderr)
        return 1
    print("\n".join(describe(v)))
    return 0


def cmd_list(args):
    doc = roster(args.file)
    spec = accounting(args.file.parent)
    qos_of = None if spec is None else people.account_qos(spec)
    grace = setting_days(args.file.parent, "people_leave_grace_days")
    shown = 0
    for login in sorted(doc.get("people") or {}, key=str):
        v = people.person_view(doc, login, grace_days=grace, qos_of=qos_of)
        qos = {q for a in v["accounts"].values() for q in (a["qos"] or [])}
        if ((args.role and args.role not in v["roles"]) or (args.account and args.account not in v["accounts"])
                or (args.qos and args.qos not in qos) or (args.status and args.status != v["status"])):  # fmt: skip
            continue
        v = in_order(v, spec)
        extra = dict.fromkeys(q for a in v["accounts"].values() for q in a["extra_qos"])
        print(f"{login:<16} {v['status']:<8} roles {','.join(v['roles']) or '-':<20} "
              f"accounts {','.join(v['accounts']) or '-':<14} "
              f"{'qos +' + ','.join(extra) + ' ' if extra else ''}"
              f"{'ends ' + v['ends'] if v['ends'] else ''}".rstrip())  # fmt: skip
        shown += 1
    print(f"{shown} of {len(doc.get('people') or {})}", file=sys.stderr)
    return 0


def draft(args):
    """people.py import: the roster draft on standard output, the notes' count on
    standard error."""
    if args.passwd == "-" and args.group == "-":
        print("import: only one of --passwd and --group may be standard input", file=sys.stderr)
        return 2
    made = people.draft_people(read_input(args.passwd), read_input(args.group), args.uid_min, args.uid_max,
                               args.home_root, args.shell, system_ids())  # fmt: skip
    sys.stdout.write(people.roster_draft_text(made))
    Path(args.groups).write_text(people.directory_groups_text(made))
    print(f"drafted {len(made.people)} people and {len(made.groups)} shared group(s) ({args.groups});"
          f" {len(made.notes)} note(s) at the end of the draft", file=sys.stderr)  # fmt: skip
    return 0


def default_files():
    return [p for p in (ROOT / "config.example" / "people.yml", CONFIG / "people.yml") if p.is_file()]


def key_value(text):
    """An argument KEY=VALUE."""
    key, eq, value = text.partition("=")
    if not (key and eq and value):
        raise argparse.ArgumentTypeError(f"{text!r} is not KEY=VALUE")
    return key, value


def day(value):
    """An argument that is a day, YYYY-MM-DD."""
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{value!r} is not a day, YYYY-MM-DD") from None


def build_parser():
    parser = cli.parser(__doc__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    roster_file = CONFIG / "people.yml"

    def command(name, summary, func, login=True):
        p = sub.add_parser(name, help=summary, description=summary)
        p.set_defaults(func=func)
        p.add_argument("--file", type=Path, default=roster_file, help=f"the roster (default: {roster_file})")
        if login:
            p.add_argument("login")
        return p

    def edits(p, message):
        """P changes the roster: its --apply commits it as MESSAGE(args)."""
        p.add_argument("--apply", action="store_true",
                       help="commit, push, deploy and check it, all in this one command")  # fmt: skip
        p.add_argument("--request", help=argparse.SUPPRESS)  # the Slack request it is of (account_requests)
        p.set_defaults(message=lambda args: f"feat(people): {message(args)}" + (
            f"\n\nAccount-Request: {args.request}" if args.request else ""))  # fmt: skip
        return p

    def takes_key(p):
        p.add_argument("--key", metavar="LINE", help="a new person's SSH public key (a line of their .pub file): with"
                       " --apply it goes into their home, in place of a first password")  # fmt: skip

    p = sub.add_parser("check", help="check rosters (default: config.example's and config's)",
                       description="Check each roster with the deploy's rules; exit 1 on any problem.")  # fmt: skip
    p.add_argument("files", nargs="*", type=Path)
    p.set_defaults(func=cmd_check)

    command("show", "what a person holds: status, days, roles, accounts and QoS, quota", cmd_show)
    p = command("list", "one line a person; filters combine", cmd_list, login=False)
    p.add_argument("--role")
    p.add_argument("--account")
    p.add_argument("--qos", help="who holds this QoS in any account")
    p.add_argument("--status", choices=["active", "leaving", "ended", "stopped", "left", "purged"])

    p = edits(command("add", "add a person with the next free UID", cmd_add), lambda a: f"add {a.login}")
    p.add_argument(
        "--account", help="their Slurm account; needed unless member_accounts give every member theirs"
    )
    p.add_argument("--name", help="their full name (the account's comment)")
    p.add_argument("--slack", help="their Slack member ID, where the roster's member_keys ask for it")
    p.add_argument("--set", action="append", default=[], type=key_value, metavar="KEY=VALUE",
                   help="a key of the roster's attributes (--set lab=a); needed where it declares the values")  # fmt: skip

    takes_key(p)
    p.add_argument("--hosts", type=lambda text: [h for h in text.split(",") if h], default=[], metavar="HOST,...",
                   help="the only hosts they may use, by inventory name (a guest, an intern); default: every host")  # fmt: skip

    p = edits(command("leave", "set a last day (--on), take it back (--cancel), or leave now", cmd_leave),
              lambda a: f"keep {a.login}" if a.cancel else f"{a.login} leaves{' on ' + a.on if a.on else ''}")  # fmt: skip
    how = p.add_mutually_exclusive_group()
    how.add_argument(
        "--on", type=day, metavar="YYYY-MM-DD", help="their last day; login lasts the grace period more"
    )
    how.add_argument("--cancel", action="store_true", help="take their last day back")

    edits(command("purge", "leave nothing of someone whose login has stopped (the entry keeps their numbers)",
                  cmd_purge), lambda a: f"purge {a.login}")  # fmt: skip

    p = edits(command("account", "change a member's Slurm accounts", cmd_account),
              lambda a: f"change {a.login}'s accounts")  # fmt: skip
    p.add_argument("--add", action="append", default=[], metavar="ACCOUNT")
    p.add_argument("--remove", action="append", default=[], metavar="ACCOUNT")
    p.add_argument("--default", metavar="ACCOUNT", help="their default account (needed with several)")

    p = edits(command("role", "grant or revoke a role (admin, docker, deployer, break_glass, ...)", cmd_role),
              lambda a: f"change {a.login}'s roles")  # fmt: skip
    p.add_argument("--grant", action="append", default=[], metavar="ROLE")
    p.add_argument("--revoke", action="append", default=[], metavar="ROLE")

    p = edits(command("qos", "grant or revoke a QoS beyond the account's, such as a PI's priority QoS", cmd_qos),
              lambda a: f"change {a.login}'s QoS")  # fmt: skip
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--grant", metavar="QOS")
    which.add_argument("--revoke", metavar="QOS")
    p.add_argument("--account", help="the account it is in (default: the one others hold it in)")

    p = sub.add_parser("quota-exception", help="temporary disk quota exceptions: grant, revoke, list",
                       description="Temporary disk quota exceptions, each with its reason and last day.")  # fmt: skip
    qsub = p.add_subparsers(dest="action", required=True, metavar="ACTION")

    def quota(name, summary, func, login=True):
        q = qsub.add_parser(name, help=summary, description=summary)
        q.set_defaults(func=func)
        q.add_argument("--file", type=Path, default=roster_file, help=f"the roster (default: {roster_file})")
        if login:
            q.add_argument("login")
        return q

    q = edits(quota("grant", "let a person hold more on a filesystem for a while", cmd_quota_grant),
              lambda a: f"grant {a.login} a quota exception")  # fmt: skip
    q.add_argument("--path", required=True, help="the filesystem, as disk_quota names it (/home)")
    q.add_argument("--factor", required=True, type=float, help="times their limit there (1.5)")
    q.add_argument("--days", type=int, help="from today")
    q.add_argument("--until", type=day, metavar="YYYY-MM-DD", help="the last day")
    q.add_argument("--reason", required=True)
    q = edits(quota("revoke", "take an exception away (every one of theirs without --path)", cmd_quota_revoke),
              lambda a: f"end {a.login}'s quota exception")  # fmt: skip
    q.add_argument("--path")
    quota("list", "every exception, the soonest to end first", cmd_quota_list, login=False)

    p = command(
        "requests",
        "the account requests approved in Slack that wait to be applied",
        cmd_requests,
        login=False,
    )
    p.add_argument(
        "--apply", action="store_true", dest="apply_them", help="apply them, each once you say yes"
    )

    takes_key(command("apply", "finish an --apply that stopped: deploy and check what is pushed", cmd_apply))

    d = people_defaults()
    p = sub.add_parser("import", help="draft a roster from a host's getent passwd and group",
                       description="Draft a roster from a host's accounts (see the top of --help).")  # fmt: skip
    p.add_argument("--passwd", required=True, help="getent passwd's output, or -")
    p.add_argument("--group", required=True, help="getent group's output, or -")
    p.add_argument("--groups", required=True, help="where to write the shared groups' directory_groups")
    p.add_argument("--uid-min", type=int, default=int(d["people_uid_min"]))
    p.add_argument("--uid-max", type=int, default=int(d["people_uid_max"]))
    p.add_argument("--home-root", default=d["people_home_root"])
    p.add_argument("--shell", default=d["people_default_shell"])
    p.set_defaults(func=draft)
    return parser


def main(argv):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.then = []  # what an edit leaves to do, said after how it is applied
    if not hasattr(args, "message"):
        return args.func(args)
    if args.apply:
        if args.file.name != roster_apply.ROSTER or not (args.file.parent / ".git").exists():
            parser.error(f"--apply commits to the site config's own repository, and {args.file} is in none")
        return applied(args)
    before = args.file.read_text()
    status = args.func(args)
    if status == 0 and args.file.read_text() != before:
        say_apply()
        for line in args.then:
            print(line)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
