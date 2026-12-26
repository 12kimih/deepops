"""ladder: the clocks of what is to be cancelled, and the cancel of exactly one job."""

import json
import sys

from judge import ROOT, Case

sys.path.insert(0, str(ROOT / "tests/lib"))
from slurm_reply import record, reply  # noqa: E402

NOW = 1798240000.5


def driven(name, function, *given, **more):
    return Case(
        name,
        more.pop("module", "ladder"),
        (function, json.dumps(given)),
        fakes=more.pop("fakes", ""),
        driver="ct-reports",
        **more,
    )


def cases():
    out = []
    state = {
        "a": {"since": NOW - 900, "seen": NOW - 100, "missed": {"m": 1}},
        "b": {"since": NOW - 5000, "seen": NOW - 700},
        "c": {"since": NOW - 5000, "seen": NOW - 600},
        "d": {"since": 1.0},
        "e": {"since": NOW - 50, "seen": NOW - 4000, "missed": {"x": 2}},
    }
    for name, ids, back, held in (
        ("nothing holds", [], 0, None), ("some hold", ["a", "new", "e"], 0, None), ("some began earlier", ["new", "a", "e"], 120.5, None), ("each began at its own time", ["new", "a"], {"new": 30, "a": 99}, None),
        ("time added up", ["a", "new", "b"], 0, {"a": 60.25, "new": 0, "b": 1e6}), ("named twice", ["a", "a"], 0, None), ("seen long ago", ["b", "c", "d"], 7, None),
    ):  # fmt: skip
        out.append(driven(f"track: {name}", "track", ids, state, NOW, 600, 3600, back, held))
    out.append(driven("track: an empty state", "track", ["x"], {}, NOW, 600, 3600, 0, None))
    for name, since, after in (
        ("just due", NOW - 60, 60),
        ("not yet", NOW - 59.9, 60),
        ("never", 0, 0),
        ("below never", 0, -5),
        ("at once", NOW, 0.5),
    ):
        out.append(driven(f"due: {name}", "due", {"since": since}, NOW, after))

    def cancel(
        name, before, after=None, job_id="100", label=None, user=None, waiting=False, same=None, **files
    ):
        whole = {
            "slurm/scontrol.jobs": before if isinstance(before, str) else reply(before),
            "slurm/scontrol.config": "SelectType = x\n",
            **files,
        }
        if after is not None:
            whole["slurm/after"] = after if isinstance(after, str) else reply(after)
        out.append(
            driven(
                f"cancel: {name}",
                "cancel",
                job_id,
                "gpu-idle",
                label,
                user,
                waiting,
                same,
                fakes="reports",
                files={k: v for k, v in whole.items() if v is not None},
            )
        )

    plain, gone = record(100, "RUNNING"), record(100, "CANCELLED")
    cancel("a job", [plain], [gone])
    cancel("one still completing", [plain], [record(100, "CANCELLED", "COMPLETING")])
    cancel("one suspended", [record(100, "SUSPENDED")], [gone])
    cancel("one that ended", [record(100, "COMPLETED")])
    cancel("one that waits", [record(100, "PENDING")])
    cancel("one that goes on", [plain], [plain])
    cancel("one that ended by itself", [plain], [record(100, "FAILED")])
    cancel("one that ended and completes", [plain], [record(100, "COMPLETED", "COMPLETING")])
    cancel("one that is forgotten at once", [plain], [])
    cancel("no such job", [])
    cancel("another has the id", [record(101, "RUNNING", array=100, task=3)])
    task = record(100, "RUNNING", array=100, task=3)
    cancel(
        "the last task of an array",
        [task, record(101, "RUNNING", array=100, task=1)],
        [record(100, "CANCELLED", array=100, task=3)],
    )
    cancel("a task by its label", [task], [record(100, "CANCELLED", array=100, task=3)], label="100_3")
    cancel("a task under another label", [task], label="100_4")
    cancel("tasks not started", [record(100, "PENDING", array=100, tasks="5-9")])
    parts = [record(100, "RUNNING", het=100), record(101, "RUNNING", het=100, offset=1)]
    cancel("the first component", parts)
    cancel(
        "the first component, the others gone",
        [parts[0], record(101, "COMPLETED", het=100, offset=1)],
        [record(100, "CANCELLED", het=100)],
    )
    cancel("a later component", parts, [record(101, "CANCELLED", het=100, offset=1)], job_id="101")
    cancel(
        "a later component that takes all",
        parts,
        job_id="101",
        **{"slurm/scontrol.config": "SchedulerParameters = whole_hetjob\n"},
    )
    cancel("the person's own", [record(100, "RUNNING", user_name="alice")], [gone], user="alice")
    cancel("another person's", [record(100, "RUNNING", user_name="bob")], user="alice")
    cancel("nobody's", [record(100, "RUNNING", user_name="")], user="alice")
    for unnamed in ("2004", ""):
        cancel(
            f"of one without a name ({unnamed})", [record(100, "RUNNING", user_name=unnamed)], user=unnamed
        )
    # What the caller judged, told by the record: the same run, or no longer.
    cancel("one still as judged", [plain], [gone], same=True)
    cancel("one not as judged", [plain], [gone], same=False)
    cancel("one that ended, as judged", [record(100, "COMPLETED")], [gone], same=True)
    # A rule on what waits.
    waits = record(100, "PENDING")
    never = record(100, "PENDING", array=100, tasks="5-9%2")
    cancel("one that waits, for a rule on those", [waits], [gone], waiting=True)
    cancel("one that waits and is not as judged", [waits], [gone], waiting=True, same=False)
    cancel("one that runs, for a rule on what waits", [plain], [gone], waiting=True)
    cancel("one that waits and goes on", [waits], [waits], waiting=True)
    cancel("one that waits and began meanwhile", [waits], [plain], waiting=True)
    ended = record(100, "CANCELLED", array=100, tasks="")
    for name, job_id, job in (
        ("by the array's number", "100", never), ("by their list", "100_[5-9%2]", never), ("whose list is cut short", "100", record(100, "PENDING", array=100, tasks="5-9,...")), ("of a step", "100", record(100, "PENDING", array=100, tasks="1-9:2")),
        ("without a list", "100", record(100, "PENDING", array=100, tasks="")),
    ):  # fmt: skip
        cancel(f"tasks not started, {name}", [job], [ended], job_id=job_id, waiting=True)
    # By the name every series has for it.
    cancel(
        "a task by its name alone",
        [task, record(103, "RUNNING", array=100, task=4)],
        [record(103, "CANCELLED", array=100, task=4)],
        job_id="100_4",
    )
    cancel("a name nobody has", [task], job_id="100_9")
    cancel("a name of no number", [task], job_id="x")
    refused = {"slurm/scancel": "scancel: error: Access/permission denied\n"}
    cancel("no cancel", [plain], **refused)
    cancel("no cancel, and nobody can tell", [plain], "not json", **refused)
    cancel("a refusal, and gone all the same", [plain], [gone], **refused)
    cancel("a refusal, and ended by itself", [plain], [record(100, "COMPLETED")], **refused)
    cancel("no client to cancel with", [waits], **refused, waiting=True)
    cancel("no answer", "", **{"slurm/scontrol.jobs": None})
    cancel("no answer afterwards", [plain], "not json")
    return out


L = "ladder"
BREAKS = [
    (L, "- r.get(\"seen\", float(\"-inf\")) > forget", "- r.get(\"seen\", now) > forget"),
    (L, "float(\"-inf\")) > stale:", "float(\"-inf\")) >= stale * 100:"),
    (L, "record = state[key] = {\"since\": now - already}", "record = state[key] = {**(record or {}), \"since\": now - already}"),
    (L, "back[key] if isinstance(back, dict) else back", "0 if isinstance(back, dict) else back"),
    (L, "record[\"since\"] = now - held[key]", "record[\"since\"] -= held[key]"),
    (L, "return after > 0 and now", "return now"),
    (L, "now - record[\"since\"] >= after", "now - record[\"since\"] > after"),
    (L, "if label is not None and slurm.job_label(job) != label:", "if False:"),
    (L, "if user is not None and unnamed(user):", "if False:"),
    (L, "if user is not None and job.get(\"user_name\") != user:", "if False:"),
    (L, "    slurm.address(job, waiting)  # refuses the record of tasks not started\n", ""),
    (L, "    if more:\n", "    if False:\n"),
    (L, "else {\"RUNNING\", \"SUSPENDED\"}", "else {\"RUNNING\"}"),
    (L, "judged = {\"PENDING\"} if waiting", "judged = {\"PENDING\", \"RUNNING\"} if waiting"),
    (L, " or (same and not same(job))", ""),
    (L, "slurm.job_records(job_id, run, \"jobs_detail\" if same else \"jobs\")", "slurm.job_records(job_id, run)"),
    (L, "job = slurm.named(job_id,", "job = slurm.with_id(job_id,"),
    (L, "slurm.with_id(job[\"job_id\"], slurm.job_records(job_id, run))", "slurm.with_id(job_id, slurm.job_records(job_id, run))"),
    (L, "failures += [refused] if refused else []", "pass"),
    (L, "        return None\n", "        return False\n"),
    (L, "    if job_holds(state) or \"PENDING\" in state:\n", "    if job_holds(state):\n"),
    (L, "    if job_holds(state) or \"PENDING\" in state:\n", "    if \"PENDING\" in state:\n"),
    (L, "failures.append(refused or f\"scancel", "failures.append(f\"scancel"),
    (L, "    if \"CANCELLED\" in state:\n        return True\n", "    return True\n"),
    ("slurm", 'marked = [f"--admin-comment={comment}"] if comment else []', "marked = []"),
    ("slurm", "re.fullmatch(r\"[0-9,:-]+\", tasks)", "tasks"),
    ("slurm", "number = re.match(r\"\\d*\", str(job_id))[0] or str(job_id)", "number = str(job_id)"),
]  # fmt: skip
