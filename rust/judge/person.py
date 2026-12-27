"""What the cases of usage's subcommands share: one person, a rules file, a Prometheus and a Slurm."""

import itertools
import json
import sys
from pathlib import Path

import records
import stub
from judge import ROOT, Case

sys.path[:0] = [str(ROOT / "roles/cluster_tools_lib/files"), str(ROOT / "tests/lib")]
from tool_config import rules_file  # noqa: E402

_names = itertools.count()
FIXTURES = Path(__file__).resolve().parents[2] / "tests/cluster-tools/fixtures/slurm-26.05"
PASSWD = "root:x:0:0::/root:/bin/sh\nann:x:1001:1001::/home/ann:/bin/sh\nbob:x:1002:1002::/home/bob:/bin/sh\n김:x:1003:1003::/home/k:/bin/sh\n"  # fmt: skip
SITE = {"hosts": ["n9", "n2", "n10"], "docs_url": "https://docs.example/", "gpu_allocation_interval": "60s"}
# How every subcommand is asked for, by itself and wrongly.
ASKED = (
    (), ("--json",), ("-u", "ann", "--json"), ("-h",), ("--help",), ("-u", "nobody-here"), ("-u",), ("--nothing",), ("-u", "김"), ("--ascii",), ("--color", "always"),
)  # fmt: skip


def asked(word, module, name, args, series=None, rules=None, site=None, slurm=None, accounting=None, answer=None, env=None, files=None, **kw):  # fmt: skip
    """`usage WORD ARGS` as ann. SERIES or ANSWER: what Prometheus gives, None for no Prometheus;
    RULES the rules file's parts; SLURM {file: records} beside ACCOUNTING, sacct's records."""
    url = "" if series is None and answer is None else stub.url(f"person-{next(_names)}", **(answer or {"series": series}))  # fmt: skip
    slurm = {file: {**data, "jobs": [records.job(**job) for job in data["jobs"]]} if isinstance(data, dict) and "jobs" in data else data
             for file, data in (slurm or {"jobs": {"jobs": [], "meta": {}}}).items()}  # fmt: skip
    given = {
        "rules.json": rules if isinstance(rules, str) else json.dumps(rules_file({"prometheus_url": url, **(rules or {})})),
        "site.json": json.dumps(SITE if site is None else site),
        "passwd": PASSWD,
        "accounting.json": accounting if isinstance(accounting, str) else json.dumps({"jobs": accounting or [], "meta": {}}),
        **{f"slurm/{file}.json": text if isinstance(text, str) else json.dumps(text) for file, text in slurm.items()},
        **(files or {}),
    }  # fmt: skip
    env = {"FIXTURES": "{dir}/slurm", "ACCOUNTING": "{dir}/accounting.json", "CLUSTER_TOOLS_SITE": "{dir}/site.json", "CLUSTER_TOOLS_USAGE_CONFIG": "{dir}/rules.json", "USER": "ann", "COLUMNS": "110", **(env or {})}  # fmt: skip
    return Case(
        f"{word}: {name}",
        "usage",
        (word, *args),
        env,
        given,
        host=["?passwd\t{dir}/passwd", "?uid\t1001"][:1],
        **kw,
    )


BROKEN = {
    "refused": {"status": 422, "body": '{"status": "error", "error": "parse error"}'}, "no JSON": {"body": "{"}, "words": {"body": "starting"}, "cut short": {"body": "{}", "short": 9},
}  # fmt: skip
