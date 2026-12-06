"""user_paths_record: what a run of the user-path suite proved, for the record.

    write(path, result, results, sources)        the run's JSON record
    textfile(result, proved, sources)            node_exporter textfile lines

A component is proven by a run when every one of its steps ran and passed (its steps:
`user:` in roles/deploy_defaults/vars/main.yml); one tier alone proves only the
components all of whose steps are in it. The record keeps, for
each proven component, the source digests its hosts were deployed from at that time
(os_updates_component_source_info, the deploy's own component record), so a later
deploy of a changed component is told apart from the one proven:

    deepops_user_paths_proven_source_info{component, source} 1
    deepops_user_paths_run_timestamp_seconds{tier} <time of the run>
    deepops_user_paths_failed_steps{tier} <steps that failed>

Standard library only.
"""

import json
import os
import tempfile
from pathlib import Path

import user_paths_coverage


def proved(results, root=None):
    """{component: "proven", "partial" or "failed"} for each component users use of
    which some step ran: proven when every one of its steps ran and passed, failed when
    one failed, partial when those that ran passed and others did not run (another tier,
    or a skip). Components none of whose steps ran are left out."""
    out = {}
    steps = user_paths_coverage.user_steps(root) if root else user_paths_coverage.user_steps()
    for component, names in steps.items():
        said = [(results.get(s) or {}).get("status") for s in names]
        if not any(st in ("pass", "fail") for st in said):
            continue
        out[component] = (
            "failed" if "fail" in said else "proven" if all(st == "pass" for st in said) else "partial"
        )
    return dict(sorted(out.items()))


def deployed_sources(series):
    """{component: [source digests]} from os_updates_component_source_info samples."""
    found = {}
    for r in series:
        m = r.get("metric") or {}
        if m.get("component") and m.get("source"):
            found.setdefault(m["component"], set()).add(m["source"])
    return {k: sorted(v) for k, v in sorted(found.items())}


def record(result, results, sources):
    """The record: the run's result, the components it proved and their sources."""
    ok = proved(results)
    return {
        **result,
        "proved": ok,
        "sources": {c: sources.get(c, []) for c, state in ok.items() if state == "proven"},
    }


def textfile(rec):
    """node_exporter textfile lines for REC (see the module docstring)."""
    from cluster_tools import prom

    values = {}
    for component, digests in rec["sources"].items():
        for digest in digests:
            values[prom.key("deepops_user_paths_proven_source_info", component=component, source=digest)] = 1
    for tier in rec["tiers"]:
        values[prom.key("deepops_user_paths_run_timestamp_seconds", tier=tier)] = rec["at"]
        failed = sum(1 for c in rec["checks"] if c["tier"] == tier and c["status"] == "fail")
        values[prom.key("deepops_user_paths_failed_steps", tier=tier)] = failed
    return prom.render(values)


def write_atomic(path, text):
    """TEXT to PATH through a temporary file in its directory (a reader never sees half)."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write(path, rec):
    write_atomic(path, json.dumps(rec, indent=2) + "\n")
