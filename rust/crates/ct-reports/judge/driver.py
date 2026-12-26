"""The functions of ct-reports that no command calls, as the Python has them:

    driver.py LIB MODULE FUNCTION ARGUMENTS      ARGUMENTS a JSON list

prints what came back as JSON, or the refusal as the command that calls it does. The
binary ct-reports-driver takes the same words but LIB (src/bin/ct-reports-driver.rs).
"""

import datetime
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from cluster_tools import (
    fs_rule,
    ladder,
    login_procs,
    mail,
    prometheus,
    site,
    site_usage,
    slurm,
    status_mail,
    usage_bill,
    xlsx,
)  # noqa: E402

site.PATH = os.environ["CLUSTER_TOOLS_SITE"]
date = datetime.date.fromisoformat


def letter(refused):
    """A sender that keeps the letter as a file, its parts apart, with the bills' record as it
    stands then, and refuses these recipients, or fails: "no" before the mail, "silent" over it. How long a packed workbook is, is the compressor's own."""

    def send(smtp, parts):
        subject, sender, recipients, text, page, attachments, message_id = parts
        record = Path("bills/state.json")
        with open("letter.json", "w") as f:
            json.dump({"smtp": [smtp["host"], smtp["port"], smtp["user"]], "subject": subject, "from": sender, "to": recipients, "text": text, "page": page,
                       "attachments": [[name, "/".join(kind), "" if name.endswith(".xlsx") else data.decode()] for name, *kind, data in attachments],
                       "id": message_id, "record": record.read_text() if record.exists() else ""},
                      f, indent=1, sort_keys=True, ensure_ascii=False)  # fmt: skip
        if refused == "no":
            raise ConnectionRefusedError(111, "Connection refused")
        if refused == "silent":
            raise mail.Unknown(TimeoutError("timed out"))
        return {who: (550, b"no such user") for who in refused}

    return send


def bill_run(bill, dry_run=False, force=False, refused=()):
    mail.build = lambda *parts: parts
    return usage_bill.run(bill, dry_run, force, sender=letter(refused), host="hub")


def bill_model(bill, span, used, earlier, maintenance, power, power_before):
    """The bill of made-up hours, [[person, account, CPU-hours, GPU-hours]]: its page, its text and
    its workbook."""
    span = tuple(map(date, span))
    hours = lambda rows: {(u, a): [c, g] for u, a, c, g in rows}  # noqa: E731
    people, groups = usage_bill.tally(hours(used), bill)
    _, before = usage_bill.tally(hours(earlier), bill)
    model = usage_bill.report(bill, span, people, groups, before, maintenance, power, power_before)
    xlsx.write("book.xlsx", usage_bill.workbook_sheets(model))
    with open("page.html", "w") as f:
        f.write(usage_bill.render_html(model, "hub <1>"))
    return usage_bill.text_body(model)


def periods(start_day, *days):
    spans = [usage_bill.period(date(day), start_day) for day in days]
    return [[str(d) for d in (*span, *usage_bill.before(span))] + [usage_bill.key(span)] for span in spans]


def tracked(ids, state, now, forget, stale, back, held):
    ladder.track(ids, state, now, forget, stale, back, held)
    return state


def cancelled(job_id, rule, label, user, waiting=False, same=None):
    failures = []
    judged = None if same is None else lambda _: same
    return [ladder.cancel(job_id, rule, failures, slurm.run, label, user, judged, waiting), failures]


def fs_act(cfg, url, state, now, here, preview, uids, found, ended):
    """act() with the login process FOUND, and what comes of ending it: true, false or why not."""
    asked = []

    def find(uid, mountpoint, measure):
        asked.append(["find", uid, mountpoint, measure])
        return found

    def end(key, uid):
        asked.append(["end", key, uid])
        if isinstance(ended, str):
            raise OSError(ended)
        return ended

    login_procs.end = end
    prom = prometheus.Prometheus(url)
    lines, failures = fs_rule.act(
        cfg, prom, state, now, slurm.run, here=here, preview=preview, uid_of=uids.__getitem__, find=find
    )
    return {"lines": lines, "failures": failures, "state": state, "asked": asked}


def busiest(uid, mount, measure):
    found = fs_rule.login_process(uid, mount, measure)
    return found and [found["key"], found["pid"], found["comm"]]


def message(sources, disks, people, failures, at):
    try:
        return site_usage.disk_message(at or 1797238800, sources, disks, people, failures)
    except ValueError as e:
        return str(e)


def site_read(sources, mounts, names, at=None):
    """Everything the site's messages read of its sources."""
    sources, failures = site_usage.load(sources, "here"), []
    disks = site_usage.collect_disks(sources, mounts, failures, at)
    people = site_usage.collect_people(sources, disks, names, failures, at)
    each = site_usage.servers([s.name for s in site_usage.own(sources)], disks, people)
    return {
        "sources": [s._asdict() for s in sources], "answers": [site_usage.answers(s) for s in sources],
        "gpus": site_usage.gpus_now(sources, failures, lambda prom: [prom.query("idle")]), "disks": disks,
        "people": [[*k, v] for k, v in people.items()], "failures": failures, "silent": site_usage.silent(failures),
        "message": message(sources, disks, people, failures, at),
        "notes": [site_usage.shared_note(mine, tops) for _, mine, tops in each], "fullest": [site_usage.fullest(mine) for _, mine, _ in each],
    }  # fmt: skip


FUNCTIONS = {
    "ladder": {"track": tracked, "due": ladder.cancel_due, "cancel": cancelled},
    "fs_rule": {"act": fs_act, "busiest": busiest},
    "status_mail": {"sizes": lambda *of: [status_mail.size(n) for n in of]},
    "site_usage": {"read": site_read, "disks": lambda *of: [site_usage.disk_of(d) for d in of], "shares": lambda *of: [site_usage.share(*s) for s in of]},
    "usage_bill": {"run": bill_run, "settle": usage_bill.settle, "model": bill_model, "periods": periods, "check": lambda bill: usage_bill.check(bill, "here")},
    "xlsx": {
        "write": lambda sheets: xlsx.write("book.xlsx", [tuple(sheet) for sheet in sheets]),
        "columns": lambda *numbers: [xlsx.column(n) for n in numbers],
    },
}  # fmt: skip


def main():
    """Ends as slurm-usage-report does, which calls the bill: a line and 1."""
    try:
        said = FUNCTIONS[sys.argv[2]][sys.argv[3]](*json.loads(sys.argv[4]))
    except (slurm.Error, RuntimeError, OSError, ValueError) as e:
        print(f"{sys.argv[2]}: {e}", file=sys.stderr)
        return 1
    print(json.dumps(said, indent=1, sort_keys=True))
    return 0


sys.exit(main())
