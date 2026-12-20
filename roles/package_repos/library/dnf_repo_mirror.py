#!/usr/bin/python
"""Point the dnf repositories a package's own .repo files define at the site's mirror."""

DOCUMENTATION = r"""
module: dnf_repo_mirror
short_description: Read a release package's repositories from the site's mirror, or from where its files say again
description:
  - A release package (epel-release, ohpc-release) ships its repositories' .repo files
    as configuration (%config(noreplace)): deepops edits them in place, as it edits their
    excludes, so every other option of a section (its excludes, its key) stays.
  - Each section of the files I(package) owns (rpm -ql) whose repository id is in
    I(read) reads that URL alone: each of its own baseurl, metalink and mirrorlist lines
    is kept commented after the marker C(#deepops-mirror:), as is its own
    skip_if_unavailable, and the mirror's baseurl line follows with skip_if_unavailable=1:
    a host whose mount of the mirror is down still installs from its other repositories.
    Every repository the package defines is covered, also one no role names
    (epel-release's epel-cisco-openh264 beside epel).
  - A section not in I(read) that the module changed before reads what it read before:
    its baseurl line goes and the marked lines come back. A section it never changed
    stays as it is. A package not installed changes nothing.
  - Returns C(paths), the files of the package with a section in I(read). Other sections,
    comments and spacing are kept. Supports check mode and diff.
options:
  package:
    description: The release package whose .repo files are edited.
    type: str
    required: true
  read:
    description: "{repository id: the mirror's base URL for it}; {} reads every one from its own source again."
    type: dict
    default: {}
"""

import os
import re
import tempfile

from ansible.module_utils import deepops_command, deepops_diff
from ansible.module_utils.basic import AnsibleModule

MARK = "#deepops-mirror: "
SECTION = re.compile(r"^\s*\[(?P<id>[^\]]+)\]\s*$")
# The lines a mirror replaces: where the repository is read from, and whether a host may go
# on without it (the mirror's storage down, a host still installs from the rest).
SOURCE = re.compile(r"^\s*(baseurl|metalink|mirrorlist|skip_if_unavailable)\s*=", re.I)


def sections(lines):
    """[(repository id, start, end)]: each section's lines after its header."""
    found, current = [], None
    for i, line in enumerate(lines):
        m = SECTION.match(line)
        if m:
            if current:
                found.append((current[0], current[1], i))
            current = (m["id"].strip(), i + 1)
    if current:
        found.append((current[0], current[1], len(lines)))
    return found


def section_body(body, baseurl):
    """A section's lines reading BASEURL alone, or (BASEURL empty) what they read before."""
    marked = any(line.startswith(MARK) for line in body)
    if baseurl:
        if marked:  # ours: the active source lines are the mirror's
            body = [line for line in body if not SOURCE.match(line)]
        else:
            body = [MARK + line if SOURCE.match(line) else line for line in body]
        last = max([i for i, line in enumerate(body) if line.startswith(MARK)], default=-1)
        return body[: last + 1] + [f"baseurl={baseurl}", "skip_if_unavailable=1"] + body[last + 1 :]
    if marked:
        return [
            line[len(MARK) :] if line.startswith(MARK) else line for line in body if not SOURCE.match(line)
        ]
    return body


def apply(text, read):
    """The new text of a .repo file (a pure function, for the tests): each section whose id
    is in READ reads its URL alone; every other reads what it read before."""
    old = text.splitlines()
    lines = list(old)
    for repo, start, end in reversed(sections(lines)):
        lines[start:end] = section_body(lines[start:end], read.get(repo, ""))
    return text if lines == old else "\n".join(lines) + "\n"


def main():
    module = AnsibleModule(
        argument_spec={
            "package": {"type": "str", "required": True},
            "read": {"type": "dict", "default": {}},
        },
        supports_check_mode=True,
    )
    p = module.params
    rc, out, _err = deepops_command.run(
        module, ["rpm", "-ql", "--", p["package"]], environ_update={"LC_ALL": "C"}
    )
    files = sorted(f for f in out.splitlines() if rc == 0 and f.endswith(".repo") and os.path.isfile(f))
    changed, paths, diffs = False, [], []
    for path in files:
        with open(path) as f:
            before = f.read()
        if any(repo in p["read"] for repo, _, _ in sections(before.splitlines())):
            paths.append(path)
        after = apply(before, p["read"])
        if after == before:
            continue
        changed = True
        diffs.append(deepops_diff.text(path, before, after))
        if not module.check_mode:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
            with os.fdopen(fd, "w") as f:
                f.write(after)
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)
            os.replace(tmp, path)
    module.exit_json(changed=changed, paths=paths, diff=diffs)


if __name__ == "__main__":
    main()
