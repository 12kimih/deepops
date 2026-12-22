#!/usr/bin/env python3
"""The QoS of past jobs as OpenMetrics text, to backfill Prometheus with.

slurm_gpu_allocated carries a job's QoS since its exporter labels it. GPU-hours of a
window before that get it from Slurm's accounting (usage_report.collect_hours), which a
site that reads a share of this cluster's hours over HTTP has not
(cluster_status_sources with match), so it shows them under no QoS. This writes, for
each minute a series without a QoS was recorded, the QoS of the job's run then
(usage_report.JOB_QOS_HISTORY), which held_util reads after the exporter's own.

Read-only: it asks Prometheus and sacct and writes the text to standard output. Run it on
a host that reads the accounting, then make blocks of it beside the database and let
Prometheus take them up (docs/slurm-cluster/slurm-monitor.md, The QoS of past jobs):

  uv run scripts/slurm/job_qos_history.py --start 2026-01-05 --end 2026-01-19 > qos.om
"""

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/deepops"), str(ROOT / "roles/cluster_tools_lib/files")]
import cli  # noqa: E402
from cluster_tools import prometheus, slurm, usage_report  # noqa: E402

STEP = 60  # seconds between samples: what the hours count by
CHUNK = 86400  # seconds asked at once: 1440 points a series (a range query's cap is 11,000)
UNLABELLED = 'max by (job_id, user, account) (slurm_gpu_allocated{qos=""})'


def recorded(prom, start, end):
    """{(job id, user, account): [times]} the allocation series without a QoS had a sample
    from START to END (Unix times)."""
    reply = prom.get("/api/v1/query_range", query=UNLABELLED, start=start, end=end, step=STEP)
    if not isinstance(reply, dict) or reply.get("status") != "success":
        raise prometheus.Error(f"Prometheus refused the range query: {reply}")
    out = {}
    for r in reply["data"]["result"]:
        labels = r["metric"]
        out[tuple(labels.get(k, "") for k in ("job_id", "user", "account"))] = [
            int(t) for t, _ in r["values"]
        ]
    return out


def run_at(runs, at):
    """The run of RUNS ((start, end, QoS), the earliest first) AT a time: the latest started
    by then (a sample outlives its job by a scrape), else the first."""
    return next((r for r in reversed(runs) if r[0] <= at), runs[0])


def samples(prom, start, end, runs_of=slurm.accounting_runs):
    """((job id, user, account, QoS), start of the run, time) of every minute from START to
    END whose job the accounting (RUNS_OF) names a QoS for."""
    for at in range(start, end, CHUNK):
        until = min(at + CHUNK, end) - STEP
        seen = recorded(prom, at, until)
        runs = runs_of(set(seen), at, until)
        for job, times in sorted(seen.items()):
            for t in times if job in runs else ():
                begun, _, qos = run_at(runs[job], t)
                yield (*job, qos), begun, t


def text(rows):
    """ROWS (samples()) as OpenMetrics text."""
    yield f"# HELP {usage_report.JOB_QOS_HISTORY} When the run of a past job with this QoS started."
    yield f"# TYPE {usage_report.JOB_QOS_HISTORY} gauge"
    for labels, begun, at in rows:
        pairs = ",".join(f'{k}="{v}"' for k, v in zip(("job_id", "user", "account", "qos"), labels))
        yield f"{usage_report.JOB_QOS_HISTORY}{{{pairs}}} {begun} {at}"
    yield "# EOF"


def when(text):
    """The Unix time of TEXT, a local date or date and time."""
    return int(datetime.fromisoformat(text).astimezone().timestamp())


def main(argv=None):
    parser = cli.parser(__doc__)
    parser.add_argument("--start", type=when, required=True, help="local time, such as 2026-01-05")
    parser.add_argument("--end", type=when, required=True, help="local time, not included")
    parser.add_argument("--url", default="http://127.0.0.1:9090", help="Prometheus (default %(default)s)")
    args = parser.parse_args(argv)
    if args.end <= args.start:
        parser.error("--end must be after --start")
    for line in text(samples(prometheus.Prometheus(args.url, timeout=120), args.start, args.end)):
        print(line)


if __name__ == "__main__":
    main()
