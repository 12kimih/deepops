"""Role settings a validator shares with the deploy, read from the role itself.

The container images the GPU checks run are pinned once, in roles/deploy_defaults
(tests/container-images keeps them digest-pinned and upstream.py keeps them current);
a validator's default is that value, never a copy. Standard library only: a validator
runs on hosts without PyYAML, so this is the one reader of a role's main.yml there:
role_block finds a top-level key, and each reader below takes its shape from it (a
scalar, a flow list, a mapping of scalars, the user environment's names).
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def role_block(role, name, part="defaults", path=None):
    """(the text after `NAME:` on its own line, the lines below it up to the next line
    that is not indented) of the top-level key NAME in roles/ROLE/PART/main.yml, or in
    PATH."""
    path = path or ROOT / "roles" / role / part / "main.yml"
    lines = Path(path).read_text().splitlines()
    for i, line in enumerate(lines):
        m = re.match(rf"{re.escape(name)}:(.*)$", line)
        if m:
            body = []
            for below in lines[i + 1 :]:
                if below and not below[0].isspace():
                    break
                body.append(below)
            return m.group(1), body
    raise KeyError(f"{path} has no top-level {name}")


def _scalar(text):
    return text.split(" #", 1)[0].strip().strip("\"'")


def role_default(role, name, part="defaults"):
    """The scalar value of NAME in roles/ROLE/PART/main.yml."""
    head, _ = role_block(role, name, part)
    value = _scalar(head)
    if not value or value[0] in "[{|>":
        raise KeyError(f"roles/{role}/{part}/main.yml: {name} is no scalar")
    return value


def role_list(role, name, part="defaults"):
    """The flow list NAME: [a, b] in roles/ROLE/PART/main.yml."""
    head, _ = role_block(role, name, part)
    m = re.fullmatch(r"\s*\[([^\]]*)\]\s*(?:#.*)?", head)
    if not m:
        raise KeyError(f"roles/{role}/{part}/main.yml: {name} is no flow list")
    return [_scalar(v) for v in m.group(1).split(",") if v.strip()]


def role_mapping(role, name, part="defaults"):
    """The block mapping NAME: of `  KEY: VALUE` scalar lines in roles/ROLE/PART/main.yml
    (a key may be quoted: "13.0")."""
    _, body = role_block(role, name, part)
    found = (re.match(r"""  (["']?)([\w.]+)\1:\s*(\S.*)$""", line) for line in body)
    return {m.group(2): _scalar(m.group(3)) for m in found if m}


def role_list_mapping(role, name, part="defaults"):
    """The block mapping NAME: of `  KEY: [a, b]` lines in roles/ROLE/PART/main.yml, each
    key's flow list (a key may be a path). Any other line in it is refused (KeyError),
    never left out."""
    _, body = role_block(role, name, part)
    out = {}
    for line in body:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.fullmatch(r"  ([^\s#'\"][^:'\"]*):\s*\[([^\]'\"]*)\]\s*(?:#.*)?", line)
        if not m:
            raise KeyError(
                f"roles/{role}/{part}/main.yml: {name} is no mapping of flow lists: {line.strip()!r}"
            )
        out[m.group(1)] = [_scalar(v) for v in m.group(2).split(",") if v.strip()]
    return out


# The two numbers the CPU knobs carry (plugins/filter/user_environment.py KINDS).
KNOB_NUMBERS = ("CLUSTER_CPUS", "CLUSTER_BUILD_JOBS")


def job_set_names(path=None):
    """The names the cluster sets inside a job (roles/user_environment_defaults): an entry
    of user_environment_defaults with a job value (`  NAME: {job: ...}`, or a `job:` line
    below the name), each `- name:` of user_environment_cpu_knobs, and KNOB_NUMBERS."""
    names = set(KNOB_NUMBERS)
    _, body = role_block("user_environment_defaults", "user_environment_defaults", path=path)
    current = None
    for line in body:
        m = re.match(r"  (\w+):(.*)", line)
        if m:
            current = m.group(1)
            if re.search(r"\bjob:\s*\S", m.group(2)):
                names.add(current)
        elif current and re.match(r"    job:\s*\S", line):
            names.add(current)
    _, body = role_block("user_environment_defaults", "user_environment_cpu_knobs", path=path)
    names |= {m.group(1) for m in (re.match(r"  - name:\s*(\w+)", line) for line in body) if m}
    return names
