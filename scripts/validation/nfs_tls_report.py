#!/usr/bin/env python3
"""The verdict of playbooks/utilities/nfs-tls-test.yml from what it measured.

nfs_tls_report.py RESULTS.json [--min-ratio R] [--json]

RESULTS is what the playbook gathered: each mount's exit status and options, the two
mounts that must be refused, the mount while the server's tlshd was down and after it
came back, each transfer's start and end (client clock), the server's /proc/stat
samples (one a second, its clock; both run chrony), and each node's published
certificate expiry lines. Prints one line per criterion and the throughput table; exits
0 when every criterion passed, 1 otherwise. Standard library only.

Criteria (docs/deepops/nfs-tls.md):
  mtls_mount        the client mounts the mtls export with its certificate, and the
                    mount holds xprtsec=mtls
  plain_mount       the plain export mounts without TLS (the baseline works)
  refused_plain     the mtls export refuses a mount without TLS
  refused_no_cert   the mtls export refuses TLS without a client certificate
  tlshd_down        with the server's tlshd stopped, a new mount fails
  tlshd_back        with it started again, the mount works
  expiry_published  both nodes publish the test certificate's expiry and read it
  throughput        each TLS transfer reaches at least min-ratio of the plain one
"""

import argparse
import json
import sys

CRITERIA = (
    "mtls_mount", "plain_mount", "refused_plain", "refused_no_cert",
    "tlshd_down", "tlshd_back", "expiry_published", "throughput",
)  # fmt: skip


def cpu_samples(lines):
    """[(time, busy jiffies, total jiffies)] from "EPOCH cpu user nice system idle iowait
    irq softirq steal ..." lines (proc(5): the aggregate "cpu" line)."""
    out = []
    for line in lines or []:
        parts = line.split()
        if len(parts) < 10 or parts[1] != "cpu":
            continue
        t = float(parts[0])
        user, nice, system, idle, iowait, irq, softirq, steal = (int(v) for v in parts[2:10])
        busy = user + nice + system + irq + softirq + steal
        out.append((t, busy, busy + idle + iowait))
    return out


def busy_share(samples, start, end):
    """The share of the server's CPU time that was busy between START and END (0 to 1,
    all its CPUs together); None without two samples inside."""
    inside = [s for s in samples if start <= s[0] <= end]
    if len(inside) < 2:
        return None
    (_, b0, t0), (_, b1, t1) = inside[0], inside[-1]
    return (b1 - b0) / (t1 - t0) if t1 > t0 else None


def _rc(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def verdict(results, min_ratio=0.8):
    """{criterion: (ok, detail)} and the throughput rows."""
    r = results
    got = {}
    mtls = r.get("mtls_mount", {})
    got["mtls_mount"] = (
        _rc(mtls.get("rc")) == 0 and "xprtsec=mtls" in mtls.get("options", ""),
        f"rc {mtls.get('rc')}, options {mtls.get('options', '')!r}",
    )
    plain = r.get("plain_mount", {})
    got["plain_mount"] = (_rc(plain.get("rc")) == 0, f"rc {plain.get('rc')}")
    tries = r.get("refused", {})
    got["refused_plain"] = (tries.get("none") == "refused", f"without TLS: {tries.get('none')}")
    got["refused_no_cert"] = (tries.get("tls") == "refused", f"TLS without a certificate: {tries.get('tls')}")
    got["tlshd_down"] = (r.get("down") == "refused", f"tlshd stopped: {r.get('down')}")
    back = r.get("back", {})
    got["tlshd_back"] = (_rc(back.get("rc")) == 0, f"tlshd started again: rc {back.get('rc')}")
    expiry = r.get("expiry", {})
    nodes_ok = {
        node: any(line.startswith("nfs_tls_test_tls_cert_not_after_seconds") for line in lines)
        and any(
            line.startswith("nfs_tls_test_tls_cert_readable") and line.split()[-1] == "1" for line in lines
        )
        for node, lines in expiry.items()
    }
    got["expiry_published"] = (len(nodes_ok) == 2 and all(nodes_ok.values()), f"{nodes_ok}")
    samples = cpu_samples(r.get("server_cpu", []))
    rows = []
    for (export, direction), times in r.get("transfers", []):
        try:
            start, end = (float(v) for v in str(times).split())
        except ValueError:
            continue  # the transfer did not finish
        seconds = end - start
        rows.append({
            "export": export, "direction": direction, "seconds": round(seconds, 2),
            "mib_per_s": round(int(r.get("mib", 0)) / seconds, 1) if seconds > 0 else None,
            "server_busy_share": busy_share(samples, start, end),
        })  # fmt: skip
    ratios = {}
    for direction in ("write", "read"):
        speed = {row["export"]: row["mib_per_s"] for row in rows if row["direction"] == direction}
        if speed.get("tls") and speed.get("plain"):
            ratios[direction] = round(speed["tls"] / speed["plain"], 3)
    got["throughput"] = (
        len(ratios) == 2 and all(v >= min_ratio for v in ratios.values()),
        f"TLS/plain {ratios} (at least {min_ratio})",
    )
    return got, rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results")
    parser.add_argument("--min-ratio", type=float, default=0.8)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    with open(args.results, encoding="utf-8") as f:
        results = json.load(f)
    got, rows = verdict(results, args.min_ratio)
    ok = all(got[c][0] for c in CRITERIA)
    if args.json:
        print(json.dumps({"ok": ok, "criteria": {c: {"ok": got[c][0], "detail": got[c][1]} for c in CRITERIA},
                          "transfers": rows}, indent=2))  # fmt: skip
    else:
        for c in CRITERIA:
            print(f"{'pass' if got[c][0] else 'FAIL'} {c}: {got[c][1]}")
        for row in rows:
            share = row["server_busy_share"]
            print(f"{row['export']:5} {row['direction']:5} {row['mib_per_s']} MiB/s in {row['seconds']} s,"
                  f" server CPU busy {'unknown' if share is None else f'{share:.1%}'}")  # fmt: skip
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
