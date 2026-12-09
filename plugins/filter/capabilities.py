"""File capabilities as `getcap` prints them, so a role can judge what a program really
has instead of what a package was meant to give it.

    {{ getcap.stdout | file_capabilities }}
        -> {"/usr/bin/enroot-aufs2ovlfs": ["cap_mknod", "cap_sys_admin"]}

    {{ held | capabilities_differing({"/usr/bin/a": ["cap_sys_admin"], "/usr/bin/b": []}) }}
        -> the paths of the second mapping that do not hold exactly what it names

A capability counts when it is both permitted and effective on the file (the "p" and "e"
flags): a program then holds it from the start, whoever runs it. A file getcap prints no
line for has none and is not in the result. Both spellings libcap has used are read:

    /usr/bin/x cap_mknod,cap_sys_admin=ep          (libcap 2.41 and later)
    /usr/bin/x = cap_mknod,cap_sys_admin+ep        (earlier)
"""

import re

# One clause of cap_to_text(3): names, an operator, flags (e, i, p).
_CLAUSE = re.compile(r"([a-z0-9_,]+)([=+-])([eip]*)")  # whole: fullmatch


def file_capabilities(text):
    found = {}
    for line in str(text).splitlines():
        words = line.split()
        if len(words) < 2:
            continue
        path, clauses = words[0], [w for w in words[1:] if w != "="]
        held = set()
        for clause in clauses:
            match = _CLAUSE.fullmatch(clause)
            if not match:
                raise ValueError(f"not a getcap line: {line!r}")
            names, operator, flags = match.groups()
            names = set(names.split(","))
            if operator == "-":
                held -= names
            elif "e" in flags and "p" in flags:
                held |= names
        if held:
            found[path] = sorted(held)
    return found


def capabilities_differing(held, wanted):
    return sorted(path for path, names in wanted.items() if sorted(held.get(path, [])) != sorted(names))


class FilterModule:
    def filters(self):
        return {"file_capabilities": file_capabilities, "capabilities_differing": capabilities_differing}
