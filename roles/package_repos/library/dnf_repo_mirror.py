#!/usr/bin/python
"""Point one dnf repository at the site's mirror, in the .repo file a package shipped."""

DOCUMENTATION = r"""
module: dnf_repo_mirror
short_description: Read one dnf repository from the site's mirror, or from where its file says again
description:
  - A release package (epel-release, ohpc-release) ships its repositories' .repo file
    as configuration (%config(noreplace)): deepops edits it in place, as it edits their
    excludes, so every other option of the section (its excludes, its key) stays.
  - With I(baseurl), the section of I(repo) in the file of I(directory) that defines it
    reads that URL alone: each of its own baseurl, metalink and mirrorlist lines is kept
    commented after the marker C(#deepops-mirror:), and one baseurl line is the mirror's.
  - With an empty I(baseurl), a section the module changed reads what it read before:
    its baseurl line goes and the marked lines come back. A section it never changed
    stays as it is.
  - A repository no file defines changes nothing (C(found) false). Other sections,
    comments and spacing are kept. Supports check mode and diff.
options:
  repo:
    description: The repository's id (its section).
    type: str
    required: true
  baseurl:
    description: The mirror's URL for it; empty to read the file's own source again.
    type: str
    default: ""
  directory:
    type: path
    default: /etc/yum.repos.d
"""

import glob
import os
import re
import tempfile

from ansible.module_utils import deepops_diff
from ansible.module_utils.basic import AnsibleModule

MARK = "#deepops-mirror: "
SECTION = re.compile(r"^\s*\[(?P<id>[^\]]+)\]\s*$")
SOURCE = re.compile(r"^\s*(baseurl|metalink|mirrorlist)\s*=", re.I)


def section_span(lines, repo):
    """(start, end) of REPO's section in LINES (the lines after its header), or None."""
    start = None
    for i, line in enumerate(lines):
        m = SECTION.match(line)
        if m and start is not None:
            return start, i
        if m and m["id"].strip() == repo:
            start = i + 1
    return (start, len(lines)) if start is not None else None


def apply(text, repo, baseurl):
    """The new text of a .repo file (a pure function, for the tests): REPO's section reads
    BASEURL alone, or (BASEURL empty) what it read before this module changed it."""
    lines = text.splitlines()
    span = section_span(lines, repo)
    if span is None:
        return text
    start, end = span
    body = lines[start:end]
    marked = any(line.startswith(MARK) for line in body)
    if baseurl:
        if marked:  # ours: the active source lines are the mirror's
            body = [line for line in body if not SOURCE.match(line)]
        else:
            body = [MARK + line if SOURCE.match(line) else line for line in body]
        last = max([i for i, line in enumerate(body) if line.startswith(MARK)], default=-1)
        body.insert(last + 1, f"baseurl={baseurl}")
    elif marked:
        body = [
            line[len(MARK) :] if line.startswith(MARK) else line for line in body if not SOURCE.match(line)
        ]
    else:
        return text
    lines[start:end] = body
    return "\n".join(lines) + "\n"


def main():
    module = AnsibleModule(
        argument_spec={
            "repo": {"type": "str", "required": True},
            "baseurl": {"type": "str", "default": ""},
            "directory": {"type": "path", "default": "/etc/yum.repos.d"},
        },
        supports_check_mode=True,
    )
    p = module.params
    for path in sorted(glob.glob(os.path.join(p["directory"], "*.repo"))):
        with open(path) as f:
            before = f.read()
        if section_span(before.splitlines(), p["repo"]) is None:
            continue
        after = apply(before, p["repo"], p["baseurl"])
        changed = after != before
        if changed and not module.check_mode:
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
            with os.fdopen(fd, "w") as f:
                f.write(after)
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)
            os.replace(tmp, path)
        module.exit_json(
            changed=changed,
            found=True,
            path=path,
            diff=deepops_diff.text(path, before, after) if changed else {},
        )
    module.exit_json(changed=False, found=False, path="")


if __name__ == "__main__":
    main()
