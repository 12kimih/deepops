"""What a fuzzer came to (rust/fuzz), given to the Python's functions and to the Rust's.

    judge.py probe --corpus DIRECTORY    a directory of files for each target of rust/fuzz

The made-up values of probe.py are what somebody thought of; a fuzzer comes to texts nobody did.
Each text is given to the functions that read such a text. An answer that differs is a value for
probe.py, or a line of PORTING.md's Known differences where nobody sends such input.
Python 3.9 or newer, standard library only.
"""

import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import probe

# The functions that take one text.
READERS = ("json", "repr", "parse_int", "parse_float", "strip", "word_characters", "words", "lines", "shell_words", "width", "unescaped", "label_value",
           "prom_parse", "cgroup", "job_path", "gres_items", "node_gpus", "gres_indexes", "tres", "hostnames", "expand_ranges", "array_tasks",
           "array_task_ids", "partition_defaults", "gres_files", "memory_mib", "reason_family", "qos_tier", "network_fstype")  # fmt: skip
# Of these, the ones that make a whole list of a range: a wide one is only slow, in both. They are
# given what Slurm gives them, one line and no JSON.
RANGES = {"hostnames", "expand_ranges", "array_tasks", "array_task_ids", "gres_files", "gres_indexes", "partition_defaults"}  # fmt: skip
WIDE = re.compile(r"\d{5,}")
SHOWN = 4  # of what a function answers otherwise


def texts(directory):
    """{text: the target that came to it}."""
    found = {}
    for path in sorted(Path(directory).glob("*/*")):
        # The first byte of these says which reply it is (fuzz_targets/slurm_json.rs).
        given = path.read_bytes()[path.parent.name == "slurm_json" :]
        found.setdefault(given.decode("utf-8", "replace").replace("\0", ""), path.parent.name)
    return found


def calls(found):
    for text, target in found.items():
        is_json = target.endswith("json")
        slow = bool(WIDE.search(text)) or text.count("[") > 3
        no_list = slow or is_json or "\n" in text
        for name in READERS:
            if not (name in RANGES and no_list) and (name != "json" or is_json):
                yield name, [text]
        if target == "slurm_text" and not slow:
            yield from (("size_parse", [text, form]) for form in probe.sizes.FORMS)
            yield from (("gres_lines", [text, "n1"]), ("glob", ["gpu10", text]), ("array_has", [text, 3]))


def answer(name, arguments):
    try:
        return json.loads(json.dumps(probe.python_answer(name, arguments)))
    except Exception as e:  # it ends the Python in a traceback, which is no contract (Known differences)
        return {"raised": repr(e)}


def main(python, binary, directory):
    """As probe.main: under the reference PYTHON; 3 where an answer differs."""
    if os.path.realpath(sys.executable) != os.path.realpath(python):
        argv = [python, str(Path(__file__)), str(binary), str(directory)]
        return subprocess.run(argv, check=False).returncode
    os.environ["TZ"] = "Asia/Seoul"
    time.tzset()
    asked = list(calls(texts(directory)))
    given = "".join(json.dumps([name, *arguments]) + "\n" for name, arguments in asked)
    done = subprocess.run([str(binary)], input=given, capture_output=True, text=True, errors="replace")
    said = done.stdout.split("\n")[:-1]
    wrong, raised = defaultdict(list), Counter()
    for (name, arguments), theirs in zip(asked, said):
        ours = answer(name, arguments)
        raised[name] += "raised" in ours
        if "raised" not in ours and not probe._alike(name, ours, json.loads(theirs)):
            wrong[name].append((arguments, json.dumps(ours), theirs))
    for name, found in sorted(wrong.items()):
        print(f"DIFFERS {name}: {len(found)}")
        for arguments, ours, theirs in sorted(found, key=lambda one: len(json.dumps(one[0])))[:SHOWN]:
            print(f"  {json.dumps(arguments)[:300]}\n    python {ours[:300]}\n    rust   {theirs[:300]}")
    differ = sum(map(len, wrong.values()))
    print(f"summary: {len(said)} of {len(asked)} calls answered, {differ} differ, {sum(raised.values())} end the Python in a traceback")  # fmt: skip
    if ends := ", ".join(f"{name} {n}" for name, n in raised.most_common() if n):
        print(f"these tracebacks: {ends}")
    return 1 if len(said) != len(asked) or done.returncode or not asked else 3 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.executable, sys.argv[1], sys.argv[2]))
