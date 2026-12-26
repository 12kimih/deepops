"""status_mail: the cluster's state in one mail a day, for those who do not read the alert
channel (roles/status_mail, docs/slurm-cluster/status-mail.md).

    status-mail <config.json>             mail today's
    status-mail <config.json> --dry-run   write it to dir/latest.html alone

Everything comes from Prometheus, so the mail says what the alerts and the dashboards
say and no host is logged in to: the alerts firing now (warning and critical; the info
ones and a person's own state, class user, are only counted: the alert channel leaves
those out too, and the mail may go to people outside), the shared filesystems' space, the
Slurm nodes and jobs, the machines that are no compute node, and the nodes with GPUs. Its
verdict is the alerts' alone, so a threshold lives in one place (roles/prometheus). When
Prometheus gives no answer the mail goes out all the same and says so: no mail at all
means this host or its way out is down.

The config: prometheus (its URL), dir (latest.html's), sender, recipients, smtp
(cluster_tools.mail), slurm_nodes (the compute nodes' names) and mounts (the local
filesystems shown beside the shared ones). Python 3.9 or newer, standard library only.
"""

import argparse
import datetime
import html
import os
import socket
import sys
import time
from collections import defaultdict

from . import mail, site
from .config import ConfigError, require
from .files import write_atomic
from .prometheus import Error, Prometheus
from .site import host_key

CONFIG_KEYS = {"prometheus": str, "dir": str, "sender": str, "recipients": list, "smtp": dict,
               "slurm_nodes": list, "mounts": list}  # fmt: skip
LEVELS = {"ok": "정상", "warning": "주의", "critical": "위험"}
EXAMPLES = 5  # of the alerts of one name
NONE = "-"

STYLE = """
body{font-family:Arial,'Malgun Gothic',sans-serif;background:#f3f5f8;color:#263238;margin:0;padding:20px}
.c{max-width:1100px;margin:auto;background:#fff;padding:28px;border-radius:10px}
h1{color:#123c69}h2{color:#165a92;border-bottom:2px solid #e5edf5;padding-bottom:7px;margin-top:32px}
table{border-collapse:collapse;width:100%;font-size:13px}
th{background:#165a92;color:#fff;padding:8px;text-align:left}
td{border-bottom:1px solid #dce3e8;padding:7px;vertical-align:top}
.b{border-radius:12px;padding:3px 9px;color:#fff;font-weight:bold;font-size:12px}
.ok{background:#2e7d32}.warning{background:#ef6c00}.critical{background:#c62828}.m{color:#607d8b}
"""


def load_config(path):
    cfg = require(path, CONFIG_KEYS)
    for name in ("recipients", "slurm_nodes", "mounts"):
        if not all(isinstance(x, str) and x for x in cfg[name]):
            raise ConfigError(f"{path}: {name} holds a name that is no text")
    if not cfg["recipients"]:
        raise ConfigError(f"{path}: recipients is empty: the mail would go to nobody")
    mail.check(cfg["smtp"], path)
    if not mail.sender(cfg):
        raise ConfigError(f"{path}: sender, or smtp.user, says whom the mail is from")
    return cfg


def size(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(value) < 1024:
            return f"{value:,.1f} {unit}"
        value /= 1024
    return f"{value:,.1f} PiB"


def percent(value):
    return f"{100 * value:.1f}%"


def by(api, expr, *labels):
    """{label value, or the tuple of them: value} of the instant query EXPR."""
    out = {}
    for s in api.query(expr):
        k = tuple(s["metric"].get(x, "") for x in labels)
        out[k[0] if len(labels) == 1 else k] = float(s["value"][1])
    return out


# --- What the mail shows ----------------------------------------------------------------


def alerts(api):
    """(level, rows, how many are only counted) of what fires now, the worst first, the
    alerts of one name in one row with the first EXAMPLES of them; the heartbeat (severity
    none) is no alert."""
    found, info = defaultdict(list), 0
    for a in api.get("/api/v1/alerts")["data"]["alerts"]:
        severity = a["labels"].get("severity", "")
        if a.get("state") != "firing" or severity == "none":
            continue
        if severity not in ("warning", "critical") or a["labels"].get("class") == "user":
            info += 1
            continue
        found[(severity != "critical", a["labels"]["alertname"])].append(
            a.get("annotations", {}).get("summary") or a["labels"]["alertname"]
        )
    rows = []
    for (mild, name), said in sorted(found.items()):
        said = sorted(set(said))
        more = [f"외 {len(said) - EXAMPLES}건"] if len(said) > EXAMPLES else []
        rows.append(("warning" if mild else "critical", name, "\n".join(said[:EXAMPLES] + more)))
    return rows[0][0] if rows else "ok", rows, info


def storage(api, mounts):
    """Each shared filesystem once (a mount's bind on another path has its size and its
    room), then this cluster's own MOUNTS of the machines that are no compute node."""
    total = by(api, "mount:shared_size_bytes:max", "device", "mountpoint")
    free = by(api, "mount:shared_avail_bytes:min", "device", "mountpoint")
    files = by(api, "1 - mount:shared_files_free:min / mount:shared_files:max", "device", "mountpoint")
    seen, rows = set(), []
    for k in sorted(total, key=lambda k: (len(k[1]), k[1])):
        same = (k[0], total[k])
        if same in seen or k not in free or total[k] <= 0:
            continue
        seen.add(same)
        rows.append((k[1], total[k], free[k], files.get(k)))
    pick = "|".join(m.replace("/", "[/]") for m in mounts)
    if pick:
        sel = f'{{mountpoint=~"{pick}",fstype!~"tmpfs|rootfs|overlay"}}'
        total = by(api, "node_filesystem_size_bytes" + sel, "host", "mountpoint")
        free = by(api, "node_filesystem_avail_bytes" + sel, "host", "mountpoint")
        files = by(api, f"1 - node_filesystem_files_free{sel} / node_filesystem_files{sel}", "host", "mountpoint")  # fmt: skip
        rows += [(f"{h}:{m}", total[h, m], free[h, m], files.get((h, m)))
                 for h, m in sorted(total, key=lambda k: (host_key(k[0]), k[1])) if (h, m) in free and total[h, m] > 0]  # fmt: skip
    return [(name, size(t), size(t - a), size(a), percent(1 - a / t), NONE if f is None else percent(f))
            for name, t, a, f in rows]  # fmt: skip


def slurm(api):
    """(nodes by state, jobs by state)."""
    nodes = by(api, "count by (state) (slurm_node_state == 1)", "state")
    jobs = [(title, by(api, f"max by (job) ({name})", "job")) for title, name in
            (("실행 중", "slurm_jobs_running"), ("대기 중", "slurm_jobs_pending"))]  # fmt: skip
    return (
        [(state, int(n)) for state, n in sorted(nodes.items())],
        [(title, int(next(iter(v.values())))) for title, v in jobs if v],
    )


def machines(api, nodes, now):
    """The machines that are no compute node: up, load, memory, uptime."""
    up = by(api, 'max by (host) (up{module="node-exporter"})', "host")
    load = by(api, "node_load1", "host")
    cpus = by(api, 'count by (host) (node_cpu_seconds_total{mode="idle"})', "host")
    used = by(api, "1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes", "host")
    boot = by(api, "node_boot_time_seconds", "host")
    rows = []
    for h in sorted(set(up) - set(nodes), key=host_key):
        rows.append((
            h, "응답" if up[h] else "응답 없음",
            f"{load[h]:.1f} / CPU {cpus[h]:.0f}개" if h in load and h in cpus else NONE,
            percent(used[h]) if h in used else NONE,
            f"{(now - boot[h]) / 86400:.1f}일" if h in boot else NONE,
        ))  # fmt: skip
    return rows


def gpu_nodes(api):
    """Each node Slurm knows GPUs of: the GPUs read, their heat and use, its power."""
    expected = by(api, "host:gpus_expected:max", "host")
    seen = by(api, "count by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)", "host")
    low = by(api, "min by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)", "host")
    high = by(api, "max by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)", "host")
    held = by(api, "max by (node) (slurm_node_gpus_alloc)", "node")
    links = by(api, "count by (host) (node_infiniband_state_id == 4)", "host")
    watts = by(api, "max by (host) (host:wall_power_watts)", "host")
    rows = []
    for h in sorted(set(expected) | set(seen), key=host_key):
        rows.append((
            h, f"{seen.get(h, 0):.0f} / {expected[h]:.0f}" if h in expected else f"{seen[h]:.0f}",
            f"{low[h]:.0f}~{high[h]:.0f}°C" if h in low else NONE,
            f"{held[h]:.0f}" if h in held else NONE,
            f"{links[h]:.0f}" if h in links else NONE,
            f"{watts[h]:,.0f} W" if h in watts else NONE,
        ))  # fmt: skip
    return rows


def collect(cfg, api, now):
    """The mail's model: {level, alerts, info, sections: [(title, heads, rows)], broken}.
    A part Prometheus cannot answer for is named in broken; the others stand."""
    model = {"level": "ok", "alerts": [], "info": 0, "sections": [], "broken": []}

    def part(title, read):
        try:
            return read()
        except (Error, KeyError, TypeError, ValueError) as e:
            model["broken"].append(f"{title}: {e}")
            return None

    found = part("경보", lambda: alerts(api))
    if found:
        model["level"], model["alerts"], model["info"] = found
    space = part("스토리지", lambda: storage(api, cfg["mounts"]))
    state = part("Slurm", lambda: slurm(api))
    hosts = part("관리 서버와 로그인 노드", lambda: machines(api, cfg["slurm_nodes"], now))
    gpus = part("GPU 노드", lambda: gpu_nodes(api))
    model["sections"] = [
        ("스토리지", ("위치", "전체", "사용", "남음", "사용률", "파일 수 사용률"), space),
        ("Slurm 노드", ("상태", "노드 수"), state and state[0]),
        ("Slurm 잡", ("상태", "잡 수"), state and state[1]),
        ("관리 서버와 로그인 노드", ("서버", "상태", "1분 부하", "메모리 사용률", "가동 시간"), hosts),
        ("GPU 노드", ("노드", "인식된 GPU", "GPU 온도", "할당된 GPU", "활성 IB 링크", "소비 전력"), gpus),
    ]
    if model["broken"]:
        model["level"] = "critical"
    return model


# --- The mail ---------------------------------------------------------------------------


def names():
    """(the cluster's name in Korean, its organisation) from the site facts."""
    info = site.info()
    try:
        found = site.names(info.get("name", ""), info.get("title", ""))
    except ValueError:
        return "클러스터", "cluster"
    return found.get("title_ko", "클러스터"), found.get("title", "")[: -len(site.TITLE_SUFFIX)] or "cluster"


def summary(model):
    """The verdict's lines: (level, what, detail)."""
    lines = [("critical", "모니터링 조회 실패", b) for b in model["broken"]] + list(model["alerts"])
    return lines or [("ok", "발생 중인 경보 없음", "")]


def render_text(model, title, when):
    out = [f"{title} 상태: {LEVELS[model['level']]}", f"생성 시각: {when}", ""]
    for level, what, detail in summary(model):
        out.append(f"- {LEVELS[level]}: {what}")
        out += [f"    {line}" for line in detail.splitlines()]
    return "\n".join(out) + "\n"


def render_html(model, title, when, host):
    e = html.escape

    def badge(level):
        return f"<span class='b {level}'>{LEVELS[level]}</span>"

    def table(heads, rows):
        body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
        return (
            "<table><tr>"
            + "".join(f"<th>{e(h)}</th>" for h in heads)
            + "</tr>"
            + (body or f"<tr><td class='m' colspan='{len(heads)}'>데이터 없음</td></tr>")
            + "</table>"
        )

    lines = [(badge(lv), e(what), e(detail).replace("\n", "<br>")) for lv, what, detail in summary(model)]
    out = [f"<html><head><meta charset='utf-8'><style>{STYLE}</style></head><body><div class='c'>",
           f"<h1>{e(title)} 일일 상태 {badge(model['level'])}</h1><p class='m'>생성 시각: {e(when)}</p>",
           "<h2>종합 판정</h2>", table(("판정", "항목", "내용"), lines)]  # fmt: skip
    if model["info"]:
        out.append(f"<p class='m'>참고 수준의 알림 {model['info']}건은 표시하지 않음</p>")
    for name, heads, rows in model["sections"]:
        out.append(f"<h2>{e(name)}</h2>" + table(heads, [[e(str(c)) for c in row] for row in rows or []]))
    out.append(f"<p class='m'>deepops status-mail on {e(host)}</p></div></body></html>")
    return "".join(out)


def run(cfg, dry_run=False, api=None, now=None, sender=mail.send, log=print):
    now = time.time() if now is None else now
    model = collect(cfg, api or Prometheus(cfg["prometheus"]), now)
    title, org = names()
    when = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")
    page = render_html(model, title, when, socket.gethostname().split(".")[0])
    path = os.path.join(cfg["dir"], "latest.html")
    write_atomic(path, page, mode=0o600)
    if dry_run:
        log(f"status mail: {LEVELS[model['level']]}; written to {path}, not sent")
        return 0
    subject = f"[{org}][{LEVELS[model['level']]}] 클러스터 상태 리포트 {when}"
    refused = sender(cfg["smtp"], mail.build(subject, mail.sender(cfg), cfg["recipients"],
                                             render_text(model, title, when), page))  # fmt: skip
    if refused:
        raise mail.Refused(refused)
    log(f"status mail: {LEVELS[model['level']]}; sent to {len(cfg['recipients'])}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="status-mail", description=__doc__.split("\n")[0])
    ap.add_argument("config")
    ap.add_argument("--dry-run", action="store_true", help="write dir/latest.html and send nothing")
    args = ap.parse_args(argv)
    try:
        return run(load_config(args.config), args.dry_run)
    except (ConfigError, OSError) as e:  # smtplib's errors are OSErrors
        print(f"status-mail: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
