"""Ansible's bool filter, for code that reads a switch outside a template (filters,
scripts that render the settings).

ansible-core's `bool` filter (ansible/plugins/filter/core.py, to_bool) takes a bool, an
int, or one of the words below in any case; anything else ("y", "enabled", "", None) it
reads as False with a deprecation warning. Module arguments read more words as true
("y", "t": module_utils/parsing/convert_bool.py), so a word only one of the two reads
as on is on in a module and off in a template. Each reader here used to keep its own
list, one of them with "y": a switch was on for one part of a deploy and off for
another. STRICT refuses what the filter only coerces, naming the value.
"""

TRUE = frozenset({"yes", "on", "true", "1"})
FALSE = frozenset({"no", "off", "false", "0"})


def to_bool(value, strict=False):
    """VALUE as Ansible's bool filter reads it; STRICT: ValueError for a value it only
    coerces (with a deprecation warning, to False)."""
    word = (
        value.lower() if isinstance(value, str) else str(value).lower() if isinstance(value, int) else value
    )
    if word in TRUE:
        return True
    if word in FALSE:
        return False
    if strict:
        raise ValueError(f"{value!r} is not a boolean: true, false, yes, no, on, off, 1 or 0")
    return False
