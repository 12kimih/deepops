"""roles/textfile_keep: the producers a refresh runs (tasks_from: refresh)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from deepops_bool import to_bool  # noqa: E402


def _truth(name, value):
    try:
        return to_bool(value.strip() if isinstance(value, str) else value, strict=True)
    except ValueError as e:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"a textfile producer's {name}: {e}") from None


def textfile_keep_producer(producer):
    """{name, textfile, empty, playbook, on} of PRODUCER, a mapping: the unit's name and the
    file it writes in node_exporter_prom_dir, which must hold something after its run
    unless empty says it has nothing to report. Without a playbook the calling role
    installs it (always on: missing, the refresh fails); another role's names the playbook
    that installs it and whether that role runs it on the host (off: left alone)."""
    from ansible.errors import AnsibleFilterError

    known = {"name", "textfile", "empty", "playbook", "on"}
    if not isinstance(producer, dict) or set(producer) - known:
        raise AnsibleFilterError(
            f"a textfile producer is {{name, textfile}}, with empty, playbook and on, not {producer!r}"
        )
    textfile = str(producer.get("textfile") or "")
    if not producer.get("name") or "/" in textfile or not textfile.endswith(".prom"):
        raise AnsibleFilterError(
            f"a textfile producer names its unit and its textfile (<name>.prom, no directory), not {producer!r}"
        )
    if "on" in producer and not producer.get("playbook"):
        raise AnsibleFilterError(f"a textfile producer with on names its playbook, not {producer!r}")
    return {
        "name": str(producer["name"]),
        "textfile": textfile,
        "empty": _truth("empty", producer.get("empty", False)),
        "playbook": str(producer.get("playbook") or ""),
        "on": _truth("on", producer.get("on", True)),
    }


class FilterModule:
    def filters(self):
        return {"textfile_keep_producer": textfile_keep_producer}
