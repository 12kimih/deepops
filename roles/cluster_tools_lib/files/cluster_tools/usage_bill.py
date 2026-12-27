"""usage_bill: each period's CPU and GPU hours of every person and group, mailed as a bill.

    slurm-usage-report --bill [--dry-run] [--force]      (cluster_tools.usage_report)
    slurm-usage-report --bill --settle PERIOD

A period runs from start_day of one month to the day before start_day of the next (1:
the calendar month); a run bills the last one that has ended, once: a period already
sent is not sent again without --force. What each job held comes from Slurm's
accounting database (sacct, every run of every job: one requeued is billed for each run
it held its resources), read a day at a time:

    CPU-hours  its allocated CPUs times its elapsed time
    GPU-hours  its allocated GPUs (gres/gpu, the untyped total) times its elapsed time

A run that crosses a period's edge counts the part within it: its elapsed time (which
leaves out time suspended) in the share of its wall time inside the period. A run still
going counts up to now, and not the seconds more sacct has of it by the time it is read. A
run of the administrators' maintenance (cluster_tools.accounting: in a MAINT reservation, or
in a partition only admin_groups may use) is in no person's or group's figure: the bill
shows its hours on their own line, so the totals still add up.

Each person's hours go to their group: groups maps a login to one (a roster attribute,
roles/slurm_usage_report), and without a map a job's own Slurm account is its group. A
person in no group is under UNASSIGNED; a login in exclude is left out of every figure.
The rates weigh the two into one figure per group, cpu * CPU-hours + gpu * GPU-hours,
and its share of the whole: an amount in currency where currency is set, a weighted use
where it is not.

With energy (the energy ledger's configuration, cluster_tools.energy_ledger) that last
figure is each group's energy in kWh instead, and the rates are not used: what its runs
reserved, priced at what their nodes really drew, plus its share of the common pool (idle
nodes, the shared hosts, maintenance, the runs of exclude). The hours go by the ledger's
groups then, each day's to the group the person had that day, and the bill names whoever
changed group within the period, so that it says one thing of a person. A day the ledger
lacks refuses the bill.

The bill is in Korean: the mail's body is the HTML report, and the same report and a
workbook (cluster_tools.xlsx: summary, groups, combined figure, people) are attached,
and kept in dir with the record of what was sent (state.json). Each group's shares are
compared with the period before, read from the database the same way.

No bill is mailed twice by itself. "sending" is in the record before the mail goes and
"sent" once the server took it, each on the disk before the next step. A run that finds a
period only "sending" (one that was killed, lost its power or its disk, or got no answer from
the mail server) cannot know whether that mail arrived: it sends nothing and fails, every
time, until a person looked in a recipient's mailbox and said it: --settle PERIOD (it
arrived) or --force (send it). The Message-ID is the same for the same bill (_message_id),
so a mail that went out twice after all shows as one.

The mail goes through smtp (cluster_tools.mail); sender is the From line (the SMTP user
without one). A period with no job at all in the database is refused, nothing sent: slurmdbd not
ready (the timer fires at boot when a run was missed), never an empty bill. Python 3.9 or
newer, standard library only.
"""

import datetime
import hashlib
import html
import json
import os
import time
from email.utils import parseaddr

from . import accounting, dates, energy_ledger, mail, site, slurm, xlsx
from .config import ConfigError
from .files import alone, set_aside, write_atomic

NUMBER = (int, float)
KEYS = {"recipients": list, "start_day": int, "rates": dict, "currency": str, "groups": dict,
        "group_title": str, "exclude": list, "admin_groups": list, "smtp": dict, "sender": str,
        "dir": str, "energy": str}  # fmt: skip
UNASSIGNED = "(미지정)"
# Slurm's word for a time it does not know (a job that never started): NO_VAL.
UNSET_TIMES = (0, 0xFFFFFFFE, 0xFFFFFFFF)
# How often, and how far apart, a read is tried again while slurmdbd does not answer.
ATTEMPTS = 10
WAIT_SECONDS = 30
# How long a run waits for another, which may be sending the period's mails.
STATE_WAIT = 600
DAY = datetime.timedelta(days=1)


def check(bill, where):
    """BILL, the config's bill, checked; {} is no bill."""
    if not bill:
        return {}
    for key, kind in KEYS.items():
        if not isinstance(bill.get(key), kind):
            raise ConfigError(f"{where}: bill.{key} is missing or not a {kind.__name__}")
    if not bill["recipients"] or not all(isinstance(r, str) and "@" in r for r in bill["recipients"]):
        raise ConfigError(f"{where}: bill.recipients are mail addresses, at least one")
    if not 1 <= bill["start_day"] <= 28:
        raise ConfigError(f"{where}: bill.start_day is a day of the month, 1 to 28")
    if set(bill["rates"]) != {"cpu", "gpu"} or not all(
        isinstance(v, NUMBER) and not isinstance(v, bool) and v >= 0 for v in bill["rates"].values()
    ):
        raise ConfigError(f"{where}: bill.rates are cpu and gpu, numbers 0 or more")
    if bill["energy"] and bill["currency"]:
        raise ConfigError(f"{where}: bill.currency prices hours by bill.rates; bill.energy uses none")
    mail.check(bill["smtp"], f"{where}: bill")
    if not mail.sender(bill):
        raise ConfigError(f"{where}: bill.sender, or bill.smtp.user, says whom the bill is from")
    return bill


# --- Periods ---------------------------------------------------------------------------


def _month_before(day):
    """The same day of the month before (DAY's day is 28 at most)."""
    first = day.replace(day=1) - DAY
    return first.replace(day=day.day)


def period(today, start_day):
    """(first day, last day) of the last period that ended by TODAY."""
    current = (
        today.replace(day=start_day)
        if today.day >= start_day
        else _month_before(today.replace(day=start_day))
    )
    return _month_before(current), current - DAY


def before(span):
    """The period before SPAN."""
    return _month_before(span[0]), span[0] - DAY


def key(span):
    return f"{span[0]:%Y%m%d}_{span[1]:%Y%m%d}"


def _epoch(day):
    return time.mktime(day.timetuple())


# --- Reading Slurm ---------------------------------------------------------------------


def read_day(day, run=slurm.run):
    """Every job run Slurm's accounting database has within DAY (local time)."""
    start, end = day.isoformat() + "T00:00:00", (day + DAY).isoformat() + "T00:00:00"
    return slurm.parse("usage", run(*slurm.QUERIES["usage"][0], f"--starttime={start}", f"--endtime={end}"))[
        "jobs"
    ]


def tres(record, kind, name=""):
    """The allocated count of the TRES KIND (cpu; gres with NAME gpu) of a job record."""
    for item in (record.get("tres") or {}).get("allocated") or []:
        if item.get("type") == kind and (item.get("name") or "") == name:
            return max(0, int(item.get("count") or 0))
    return 0


def runs(span, now, read=read_day, attempts=ATTEMPTS, wait=WAIT_SECONDS, sleep=time.sleep, maint=None):
    """{(cluster, job id, start): (user, account, cpus, gpus, start, end, elapsed,
    maintenance)} of every job run within SPAN; a run still going ends NOW; maintenance:
    whether it ran in MAINT's (an accounting.Maintenance) reservations or partitions. A
    read Slurm does not answer is tried again ATTEMPTS times, WAIT seconds apart."""
    maint = maint or accounting.Maintenance()
    found = {}
    day = span[0]
    while day <= span[1]:
        for attempt in range(attempts):
            try:
                records = read(day)
                break
            except slurm.Error:
                if attempt == attempts - 1:
                    raise
                sleep(wait)
        for r in records:
            t = r.get("time") or {}
            start, end = t.get("start") or 0, t.get("end") or 0
            if start in UNSET_TIMES:
                continue
            end = now if end in UNSET_TIMES or end > now else end
            found[(r.get("cluster"), r.get("job_id"), start)] = (
                r.get("user") or "", r.get("account") or "", tres(r, "cpu"), tres(r, "gres", "gpu"), start, end,
                max(0, t.get("elapsed") or 0), accounting.is_maintenance(r, maint),
            )  # fmt: skip
        day += DAY
    return found


def hours(found, span, maintenance=False, groups=None):
    """{(user, account): [CPU-hours, GPU-hours]} of FOUND (runs()) within SPAN: the runs
    of maintenance with MAINTENANCE, the others without. With GROUPS ({day: {login: group}},
    every day of SPAN) each day's hours stand under the person's group of that day in the
    account's place."""
    if groups is not None:
        out = {}
        for day, of in groups.items():
            for (user, _), (cpu, gpu) in hours(found, (day, day), maintenance).items():
                rec = out.setdefault((user, of.get(user) or ""), [0.0, 0.0])
                rec[0], rec[1] = rec[0] + cpu, rec[1] + gpu
        return out
    lo, hi = _epoch(span[0]), _epoch(span[1] + DAY)
    out = {}
    for user, account, cpus, gpus, start, end, elapsed, maint in found.values():
        if maint != maintenance:
            continue
        wall = end - start
        inside = max(0, min(end, hi) - max(start, lo))
        if wall <= 0 or inside <= 0:
            continue
        # sacct was read after NOW: a run still going has some seconds more there than it is given.
        h = min(elapsed, wall) * inside / wall / 3600
        rec = out.setdefault((user, account), [0.0, 0.0])
        rec[0] += h * cpus
        rec[1] += h * gpus
    return out


def tally(used, bill):
    """(people, groups) of USED (hours()): {user: {group, cpu, gpu}} with each person's
    group the one most of their GPU, then CPU, hours went to; {group: {cpu, gpu}}."""
    groups, people, split = {}, {}, {}
    for (user, account), (cpu, gpu) in used.items():
        if not user or user in bill["exclude"] or (cpu <= 0 and gpu <= 0):
            continue
        group = (bill["groups"].get(user) or UNASSIGNED) if bill["groups"] else (account or UNASSIGNED)
        g = groups.setdefault(group, {"cpu": 0.0, "gpu": 0.0})
        g["cpu"], g["gpu"] = g["cpu"] + cpu, g["gpu"] + gpu
        s = split.setdefault(user, {}).setdefault(group, [0.0, 0.0])
        s[0], s[1] = s[0] + gpu, s[1] + cpu
    for user, by_group in split.items():
        main = max(sorted(by_group), key=lambda g: by_group[g])
        people[user] = {"group": main, "gpu": sum(v[0] for v in by_group.values()),
                        "cpu": sum(v[1] for v in by_group.values())}  # fmt: skip
    return people, groups


def _by_day(bill, groups):
    """BILL as tally() takes it for hours that stand under GROUPS' own already."""
    return bill if groups is None else {**bill, "groups": {}}


def energy(bill, span):
    """(SPAN's energy by group, as the ledger reports it, each day's {login: group}); (None,
    None) where the bill uses none."""
    if not bill["energy"]:
        return None, None
    cfg = energy_ledger.load_config(bill["energy"])
    days = energy_ledger.period_days(cfg, *span)
    groups = {day: led.get("groups") or {} for day, led in days.items()} if bill["groups"] else None
    return energy_ledger.report(days, cfg, set(bill["exclude"])), groups


def moves(groups, used, exclude=()):
    """[(login, group before, group after, the first day of it)] of whoever has hours of USED
    (hours() by GROUPS, {day: {login: group}}) under more than one group, as tally() counts
    them without the logins in EXCLUDE: who changed group without any under the one before is
    told in no two ways."""
    under = {}
    for (user, group), figures in used.items():
        if user and user not in exclude and max(figures) > 0:
            under.setdefault(user, set()).add(group)
    out = []
    for user in sorted(u for u, names in under.items() if len(names) > 1):
        had = None
        for day, of in sorted((groups or {}).items()):
            now = of.get(user) or UNASSIGNED
            if had is not None and now != had:
                out.append((user, had, now, day))
            had = now
    return out


def combined(figures, rates):
    return figures["cpu"] * rates["cpu"] + figures["gpu"] * rates["gpu"]


# --- The bill ---------------------------------------------------------------------------


def titles():
    """(the cluster's name in Korean, its organisation) from the site facts."""
    info = site.info()
    try:
        names = site.names(info.get("name", ""), info.get("title", ""))
    except ValueError:
        names = {}
    org = names.get("title", "")[: -len(site.TITLE_SUFFIX)] if names else ""
    return names.get("title_ko", "클러스터"), org


def _rate(value):
    """A rate as it is written: every digit of it, no zeros behind."""
    return f"{value:.15g}"


def _share(value, total):
    return value / total * 100 if total > 0 else 0.0


def _pct(p):
    return f"{p:.4f}%" if 0 < p < 0.01 else f"{p:.2f}%"


def _trend(share, before_share):
    if before_share is None:
        return "-"
    diff = share - before_share
    return f"▲ {diff:+.2f}%p" if diff > 0.01 else f"▼ {diff:+.2f}%p" if diff < -0.01 else "─"


def energy_section(bill, now, earlier):
    """(the section, its note) of each group's energy: NOW and EARLIER as energy() gives
    them (EARLIER None: no period before to compare with)."""
    gt = bill["group_title"]
    before_percent = {r["lab"]: r["percent"] for r in earlier["labs"]} if earlier else {}
    rows = [
        (UNASSIGNED if r["lab"] == energy_ledger.UNASSIGNED else r["lab"],
         f"직접 {r['direct_kwh']:,.1f} + 공동 {r['common_kwh']:,.1f}", r["total_kwh"], r["percent"],
         before_percent.get(r["lab"]))
        for r in now["labs"] if r["total_kwh"] > 0
    ]  # fmt: skip
    note = (
        f"{gt}별 전력량 = 직접 + 공동. 직접: 노드에서 잰 전력을 그 노드의 잡들이 할당받은 CPU와 GPU의 정격 전력 비율로 나눈 값. "
        f"공동: 어느 잡도 쓰지 않은 전력(빈 노드, 관리 서버, 유지보수) {now['pool']['total_kwh']:,.1f} kWh를 "
        + {
            "equal": f"사용 중인 계정이 있는 {gt}에 똑같이 나눈 값.",
            "users": f"이 기간에 잡을 실행한 {gt}에 똑같이 나눈 값.",
            "direct": f"{gt}의 직접 전력에 비례해 나눈 값.",
        }[now["pool_split"]]
    )  # fmt: skip
    if now["charged_by_rating_kwh"]:
        days = dates.listed(datetime.date.fromisoformat(d) for d in now["charged_by_rating_days"])
        note += (f" 전력을 재지 못한 시간만은 잡의 정격 전력 x 시간으로 계산: {now['charged_by_rating_kwh']:,.1f} kWh "
                 f"({days}).")  # fmt: skip
    return {
        "title": f"{gt}별 전력량", "kind": "combined", "name": gt, "unit": "전력량(kWh)", "rows": rows,
    }, note  # fmt: skip


def report(bill, span, people, groups, earlier, maintenance=None, power=None, power_before=None, moved=()):
    """The bill's model: what the HTML, the workbook and the mail's text all show.
    EARLIER: the period before's groups; MAINTENANCE: {cpu, gpu}, the hours of the
    administrators' maintenance, in no figure. POWER and POWER_BEFORE: energy()'s report of
    SPAN and of the period before. MOVED: moves()."""
    maintenance = maintenance or {"cpu": 0.0, "gpu": 0.0}
    rates, gt = bill["rates"], bill["group_title"]
    total = {k: sum(g[k] for g in groups.values()) for k in ("cpu", "gpu")}
    total["combined"] = sum(combined(g, rates) for g in groups.values())
    before_total = {k: sum(g[k] for g in earlier.values()) for k in ("cpu", "gpu")}
    before_total["combined"] = sum(combined(g, rates) for g in earlier.values())

    def before_share(group, kind):
        if group not in earlier or before_total[kind] <= 0:
            return None
        value = combined(earlier[group], rates) if kind == "combined" else earlier[group][kind]
        return _share(value, before_total[kind])

    def ranked(rows, kind, value=lambda v, k: v[k]):
        return sorted(
            ((n, value(v, kind)) for n, v in rows.items() if value(v, kind) > 0), key=lambda x: (-x[1], x[0])
        )

    sections = []
    for kind, word in (("cpu", "CPU"), ("gpu", "GPU")):
        sections.append({
            "title": f"사용자별 {word}", "kind": kind, "name": "사용자", "unit": "사용량(h)",
            "rows": [(u, people[u]["group"], h, _share(h, total[kind]), None) for u, h in ranked(people, kind)],
        })  # fmt: skip
    for kind, word in (("cpu", "CPU"), ("gpu", "GPU")):
        sections.append({
            "title": f"{gt}별 {word}", "kind": kind, "name": gt, "unit": "사용량(h)",
            "rows": [(g, "", h, _share(h, total[kind]), before_share(g, kind)) for g, h in ranked(groups, kind)],
        })  # fmt: skip
    money = bool(bill["currency"])
    sections.append({
        "title": f"{gt}별 {'청구 금액' if money else 'CPU, GPU 합산 사용 비율'}", "kind": "combined", "name": gt,
        "unit": f"금액({bill['currency']})" if money else "가중 사용량",
        "rows": [(g, "", v, _share(v, total["combined"]), before_share(g, "combined"))
                 for g, v in ranked(groups, "combined", lambda v, _: combined(v, rates))],
    })  # fmt: skip
    rate_text = f"CPU core-hour x {_rate(rates['cpu'])} + GPU-hour x {_rate(rates['gpu'])}"
    note = (f"{rate_text} ({bill['currency']})" if money
            else f"{rate_text} 기준 가중 사용량(금액 아님), 비율은 전체 대비 {gt}별 비중")  # fmt: skip
    if power:
        sections[-1], note = energy_section(bill, power, power_before)
        total["combined"] = sum(r[2] for r in sections[-1]["rows"])
    title_ko, org = titles()
    return {
        "title": f"{title_ko} 자원 사용 리포트", "org": org, "span": span, "group_title": gt,
        "cpu": total["cpu"], "gpu": total["gpu"], "combined": total["combined"], "money": money,
        "people": len(people), "groups": len(groups), "note": note, "sections": sections,
        "has_before": bool(earlier), "rates": rates, "currency": bill["currency"],
        "maintenance": maintenance, "moved": list(moved),
    }  # fmt: skip


def _fmt_span(span):
    return f"{dates.day(span[0])} ~ {dates.day(span[1])}"


STYLE = (
    "body{font-family:'Segoe UI',Arial,sans-serif;background:#f4f6fb;color:#333;padding:20px}"
    ".c{max-width:980px;margin:0 auto;background:#fff;padding:32px;border-radius:12px}"
    "h1{color:#003b6f;text-align:center;border-bottom:2px solid #eee;padding-bottom:15px;font-size:1.5em}"
    "h2{color:#0056b3;margin-top:36px;border-left:5px solid #28a745;padding-left:10px}"
    "h2.gpu{border-color:#ff5722;color:#ff5722}h2.combined{border-color:#00897b;color:#00897b}"
    ".s{background:#eef7ff;padding:16px;border-radius:10px;margin:20px 0;border-left:5px solid #0056b3}"
    ".s td{border:none;font-size:1.1em}.s b{color:#0056b3}"
    "table{width:100%;border-collapse:collapse;margin-bottom:20px}"
    "th{background:#0056b3;color:#fff;padding:8px;text-align:left}td{padding:6px 8px;border-bottom:1px solid #eee}"
    ".v{text-align:right;font-family:monospace}.p{text-align:right;font-weight:bold}.m{font-size:.82em;color:#888}"
    ".bg{background:#e0e0e0;border-radius:4px;height:10px;width:120px}.f{height:10px;border-radius:4px;background:#28a745}"
    ".f.gpu{background:#ff5722}.f.combined{background:#00897b}.n{background:#f0f8f7;border-left:4px solid #00897b;"
    "padding:10px 14px;color:#355}.up{color:#e53935;font-weight:bold}.dn{color:#1e88e5;font-weight:bold}"
)


def _maintenance_line(model):
    m = model["maintenance"]
    return f"관리자 유지보수 작업 (합계 제외): CPU {m['cpu']:,.2f} h, GPU {m['gpu']:,.2f} h"


def _moved_line(model):
    """Who changed group within the period; "" for nobody."""
    said = [f"{user} ({had} → {now}, {dates.day(day)}부터)" for user, had, now, day in model["moved"]]
    return f"기간 중 소속이 바뀐 사용자: {', '.join(said)}" if said else ""


def render_html(model, host=""):
    e = html.escape
    out = [f"<html><head><meta charset='utf-8'><style>{STYLE}</style></head><body><div class='c'>",
           f"<h1>{e(model['title'])}</h1><p style='text-align:center'>기간: {_fmt_span(model['span'])}</p>",
           "<table class='s'><tr>",
           f"<td>CPU: <b>{model['cpu']:,.2f} h</b></td><td>GPU: <b>{model['gpu']:,.2f} h</b></td>",
           f"<td>활성 사용자: <b>{model['people']}</b></td><td>활성 {e(model['group_title'])}: <b>{model['groups']}</b></td>",
           "</tr></table>", f"<p class='m'>{e(_maintenance_line(model))}</p>"]  # fmt: skip
    if model["moved"]:
        out.append(f"<p class='m'>{e(_moved_line(model))}</p>")
    for sec in model["sections"]:
        trend = sec["name"] != "사용자" and model["has_before"]
        out.append(f"<h2 class='{sec['kind']}'>{e(sec['title'])}</h2>")
        if sec["kind"] == "combined":
            out.append(f"<div class='n'>{e(model['note'])}</div>")
        out.append(f"<table><tr><th>순위</th><th>{e(sec['name'])}</th><th class='v'>{e(sec['unit'])}</th>"
                   f"<th class='p'>비율</th><th>그래프</th>{'<th>이전 기간 대비</th>' if trend else ''}</tr>")  # fmt: skip
        if not sec["rows"]:
            out.append(
                f"<tr><td colspan='{6 if trend else 5}' style='text-align:center'>데이터 없음</td></tr>"
            )
        for i, (name, group, value, share, before_share) in enumerate(sec["rows"], 1):
            label = e(name) + (f" <span class='m'>({e(group)})</span>" if group else "")
            t = _trend(share, before_share)
            cls = "up" if t.startswith("▲") else "dn" if t.startswith("▼") else "m"
            out.append(
                f"<tr><td style='text-align:center'>{i}</td><td>{label}</td><td class='v'>{value:,.2f}</td>"
                f"<td class='p'>{_pct(share)}</td><td><div class='bg'><div class='f {sec['kind']}' "
                f"style='width:{min(share, 100):.2f}%'></div></div></td>"
                + (f"<td class='{cls}'>{e(t)}</td>" if trend else "")
                + "</tr>"
            )
        out.append("</table>")
    out.append(f"<p style='text-align:center;color:#999;margin-top:40px'>deepops slurm-usage-report"
               f"{(' on ' + e(host)) if host else ''}</p></div></body></html>")  # fmt: skip
    return "".join(out)


def workbook_sheets(model):
    gt = model["group_title"]
    summary = [["항목", "값"], ["기간", _fmt_span(model["span"])], ["CPU 사용량(h)", round(model["cpu"], 2)],
               ["GPU 사용량(h)", round(model["gpu"], 2)], ["활성 사용자 수", model["people"]],
               [f"활성 {gt} 수", model["groups"]], ["계산 기준", model["note"]],
               ["유지보수 CPU 사용량(h, 합계 제외)", round(model["maintenance"]["cpu"], 2)],
               ["유지보수 GPU 사용량(h, 합계 제외)", round(model["maintenance"]["gpu"], 2)]]  # fmt: skip
    if model["moved"]:
        summary.append(["기간 중 소속이 바뀐 사용자", _moved_line(model).partition(": ")[2]])
    by = {s["title"]: s for s in model["sections"]}
    cpu, gpu = by[f"{gt}별 CPU"], by[f"{gt}별 GPU"]
    group_rows = {}
    for name, _, h, share, _ in cpu["rows"]:
        group_rows.setdefault(name, [0.0, 0.0, 0.0, 0.0])[0:2] = [h, share]
    for name, _, h, share, _ in gpu["rows"]:
        group_rows.setdefault(name, [0.0, 0.0, 0.0, 0.0])[2:4] = [h, share]
    groups = [["순위", gt, "CPU(h)", "CPU 비율(%)", "GPU(h)", "GPU 비율(%)"]]
    for i, (name, v) in enumerate(sorted(group_rows.items(), key=lambda x: (-x[1][2], -x[1][0], x[0])), 1):
        groups.append([i, name, round(v[0], 2), round(v[1], 4), round(v[2], 2), round(v[3], 4)])
    comb = model["sections"][-1]
    combined_rows = [["순위", gt, comb["unit"], "비율(%)", "내역"]]
    combined_rows += [
        [i, n, round(v, 2), round(s, 4), part] for i, (n, part, v, s, _) in enumerate(comb["rows"], 1)
    ]
    users_cpu = {u: (g, h, s) for u, g, h, s, _ in by["사용자별 CPU"]["rows"]}
    users_gpu = {u: (g, h, s) for u, g, h, s, _ in by["사용자별 GPU"]["rows"]}
    people = [["순위", "사용자", gt, "CPU(h)", "CPU 비율(%)", "GPU(h)", "GPU 비율(%)"]]
    names = sorted(set(users_cpu) | set(users_gpu),
                   key=lambda u: (-users_gpu.get(u, ("", 0, 0))[1], -users_cpu.get(u, ("", 0, 0))[1], u))  # fmt: skip
    for i, u in enumerate(names, 1):
        c, g = users_cpu.get(u, ("", 0.0, 0.0)), users_gpu.get(u, ("", 0.0, 0.0))
        people.append([i, u, c[0] or g[0], round(c[1], 2), round(c[2], 4), round(g[1], 2), round(g[2], 4)])
    return [("요약", summary, [22, 60]), (f"{gt}별 사용량", groups, [8, 22, 14, 14, 14, 14]),
            (comb["title"], combined_rows, [8, 22, 18, 14, 34]), ("사용자별 사용량", people, [8, 18, 22, 14, 14, 14, 14])]  # fmt: skip


def text_body(model):
    lines = [model["title"], f"기간: {_fmt_span(model['span'])}", "",
             f"CPU {model['cpu']:,.2f} h, GPU {model['gpu']:,.2f} h, 활성 사용자 {model['people']}, "
             f"활성 {model['group_title']} {model['groups']}", _maintenance_line(model),
             *([_moved_line(model)] if model["moved"] else []), "",
             model["sections"][-1]["title"]]  # fmt: skip
    lines += [
        f"{i}. {n}: {v:,.2f} ({_pct(s)})"
        for i, (n, _, v, s, _) in enumerate(model["sections"][-1]["rows"], 1)
    ]
    lines += ["", model["note"], "", "자세한 내용: 첨부된 HTML 리포트와 Excel 파일"]
    return "\n".join(lines) + "\n"


def _message_id(bill, model):
    """The same for the same figures of the same period of this cluster's bill, whenever and
    wherever it is sent, so a mail server or a reader sees that a second one is the first
    again; a bill that was corrected in between is another mail."""
    sender = parseaddr(mail.sender(bill))[1]
    what = "\n".join((site.info().get("name", ""), sender, render_html(model)))
    digest = hashlib.sha256(what.encode()).hexdigest()[:16]
    return f"<usage-bill.{key(model['span'])}.{digest}@{sender.rpartition('@')[2] or 'localhost'}>"


def message(bill, model, page, book_path):
    name = f"cluster_report_{key(model['span'])}"
    with open(book_path, "rb") as f:
        book = f.read()
    return mail.build(
        f"[{model['org'] or 'cluster'}] 클러스터 사용량 리포트 ({_fmt_span(model['span'])})",
        mail.sender(bill),
        bill["recipients"],
        text_body(model),
        page,
        [(f"{name}.html", "text", "html", page.encode()),
         (f"{name}.xlsx", "application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet", book)],
        _message_id(bill, model),
    )  # fmt: skip


def read_state(path):
    """The record of the bills, {"sending": {period: when}, "sent": {period: when}}: the first
    those whose mail was begun and not seen to its end. None yet where there is no file.
    RuntimeError where the file does not say: a bill that went out would be mailed again."""
    try:
        with open(path) as f:
            state = json.load(f)
        sent, sending = state["sent"], state.get("sending", {})
        if not isinstance(sent, dict) or not isinstance(sending, dict):
            raise TypeError("its sent or sending is no object")
    except FileNotFoundError:
        return {"sending": {}, "sent": {}}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"{path} does not say which bills were sent ({type(e).__name__}: {e}); "
                           "nothing sent (--force sends this one and begins the record anew)") from e  # fmt: skip
    return {"sending": sending, "sent": sent}


def _write_state(path, state):
    write_atomic(path, json.dumps(state, indent=1, sort_keys=True), mode=0o600)


def _moment(now):
    return datetime.datetime.fromtimestamp(now).isoformat(timespec="seconds")


def _unknown(period_key, at):
    return (f"the mail of {period_key} was being sent at {at} and no run saw whether it went; look in a "
            f"recipient's mailbox. It arrived: slurm-usage-report --bill --settle {period_key}")  # fmt: skip


def settle(bill, period_key, now=None, log=print):
    """Note the bill of PERIOD_KEY (key()), which was being sent, as sent: a person saw that it
    arrived. RuntimeError where none is."""
    path = os.path.join(bill["dir"], "state.json")
    os.makedirs(bill["dir"], mode=0o700, exist_ok=True)
    with alone(path, "slurm-usage-report --bill --settle", STATE_WAIT):
        state = read_state(path)
        if period_key not in state["sending"]:
            open_ones = ", ".join(sorted(state["sending"])) or "none"
            raise RuntimeError(f"no bill of {period_key!r} is being sent (being sent: {open_ones})")
        del state["sending"][period_key]
        state["sent"][period_key] = _moment(time.time() if now is None else now)
        _write_state(path, state)
    log(f"usage bill: {period_key} is noted as sent")
    return 0


def run(bill, *args, **kw):
    """_run, one at a time: two at once would both find the period not sent."""
    os.makedirs(bill["dir"], mode=0o700, exist_ok=True)
    with alone(os.path.join(bill["dir"], "state.json"), "slurm-usage-report --bill", STATE_WAIT):
        return _run(bill, *args, **kw)


def _run(
    bill,
    dry_run=False,
    force=False,
    today=None,
    now=None,
    read=read_day,
    sender=mail.send,
    log=print,
    host="",
    maint=None,
):
    """Bill the last period that ended; 0, or RuntimeError when the database holds no job of
    it, or when a bill's mail was begun and its end is not known (_unknown): this period's,
    and nothing is sent, or an earlier one's, said at the end.
    MAINT: the accounting.Maintenance of this period and the one before (read from Slurm
    without)."""
    now = time.time() if now is None else now
    span = period(today or datetime.date.today(), bill["start_day"])
    state_path = os.path.join(bill["dir"], "state.json")
    broken = False
    try:
        state = read_state(state_path)
    except RuntimeError:
        if not force and not dry_run:
            raise
        broken, state = True, {"sending": {}, "sent": {}}
    if not force and not dry_run:
        if key(span) in state["sending"]:
            raise RuntimeError(f"nothing sent: {_unknown(key(span), state['sending'][key(span)])}; "
                               "it did not: slurm-usage-report --bill --force")  # fmt: skip
        if key(span) in state["sent"]:
            log(
                f"usage bill: {_fmt_span(span)} was sent at {state['sent'][key(span)]}; --force sends it again"
            )
            return _all_known(state)
    if maint is None:
        first, last = before(span)[0], span[1] + DAY
        maint = accounting.maintenance(first.isoformat(), last.isoformat(), bill["admin_groups"])
    found = runs(span, now, read, maint=maint)
    if not found:
        raise RuntimeError(f"no job ran within {_fmt_span(span)} by Slurm's accounting database: "
                       "slurmdbd not ready, or nothing ran; nothing sent")  # fmt: skip
    try:
        power, by_day = energy(bill, span)
    except energy_ledger.Incomplete as e:
        raise RuntimeError(f"{e}; nothing sent") from e
    used = hours(found, span, groups=by_day)
    people, groups = tally(used, _by_day(bill, by_day))
    spent = hours(found, span, maintenance=True)
    maintenance = {"cpu": sum(v[0] for v in spent.values()), "gpu": sum(v[1] for v in spent.values())}
    try:
        power_before, by_day_before = energy(bill, before(span))
    except energy_ledger.Incomplete:
        power_before = by_day_before = None  # the ledger began within it: no change to show
    found_before = runs(before(span), now, read, maint=maint)
    _, earlier = tally(hours(found_before, before(span), groups=by_day_before), _by_day(bill, by_day_before))
    moved = moves(by_day, used, bill["exclude"]) if by_day else ()
    model = report(bill, span, people, groups, earlier, maintenance, power, power_before, moved)
    page = render_html(model, host)
    base = os.path.join(bill["dir"], f"cluster_report_{key(span)}")
    write_atomic(base + ".html", page, mode=0o600)
    xlsx.write(base + ".xlsx.tmp", workbook_sheets(model))
    os.chmod(base + ".xlsx.tmp", 0o600)
    os.replace(base + ".xlsx.tmp", base + ".xlsx")
    if dry_run:
        log(f"usage bill: {_fmt_span(span)} written to {base}.html and .xlsx; not sent (--dry-run)")
        return 0
    msg = message(bill, model, page, base + ".xlsx")
    if broken:
        log(
            f"usage bill: the record that did not say which bills were sent is kept as {set_aside(state_path)}"
        )
    earlier_try = state["sending"].get(key(span))
    state["sending"][key(span)] = _moment(now)
    _write_state(state_path, state)
    try:
        refused = sender(bill["smtp"], msg)
    except mail.Unknown as e:
        raise RuntimeError(f"{e}: {_unknown(key(span), _moment(now))}; "
                           "it did not: slurm-usage-report --bill --force") from e  # fmt: skip
    except Exception:
        # It did not go: the next run sends it, unless an earlier one's is still not known.
        if earlier_try is None:
            del state["sending"][key(span)]
        else:
            state["sending"][key(span)] = earlier_try
        _write_state(state_path, state)
        raise
    del state["sending"][key(span)]
    state["sent"][key(span)] = _moment(now)
    _write_state(state_path, state)
    if refused:
        raise mail.Refused(refused)
    log(f"usage bill: {_fmt_span(span)} sent to {len(bill['recipients'])} recipient(s): "
        f"{model['people']} people, {model['groups']} groups")  # fmt: skip
    return _all_known(state)


def _all_known(state):
    """0, or RuntimeError naming the bills, none this run's, whose mail nobody saw to its end."""
    if state["sending"]:
        raise RuntimeError("; ".join(_unknown(k, at) for k, at in sorted(state["sending"].items())))
    return 0
