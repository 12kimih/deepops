"""prom: the Prometheus text format node_exporter's textfile collector reads.

    key("slurm_gpu_configured", node="gpu1")  -> a hashable series identity
    series(name, {labels}, value)            -> one line
    render({key: value})                     -> the lines, sorted, newline-terminated
    parse(text)                              -> {key: value}, the inverse of render

Label values are escaped (backslash, quote, newline) as the format requires, and made
UTF-8 first: a name that is not (a file name's bytes as surrogates, os's
surrogateescape) keeps those bytes as \\xNN, so no file name anyone makes stops a
textfile being written. label_value is that escape, for a writer that writes its own
lines. Python 3.9 or newer, standard library only.
"""

import re

_LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})? (\S+)$")
_PAIR = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')
_UNESCAPE = {"\\\\": "\\", '\\"': '"', "\\n": "\n"}


def _utf8(text):
    """TEXT as text UTF-8 can carry: each byte that is no UTF-8 (a surrogate os made of
    it) as \\xNN, any other lone surrogate as \\uNNNN."""
    try:
        return text.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
    except UnicodeEncodeError:
        return text.encode("utf-8", "backslashreplace").decode("utf-8")


def label_value(value):
    """VALUE as a label value of the text format: UTF-8, then backslash, quote and newline
    escaped."""
    return _utf8(str(value)).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def key(name, /, **labels):
    """The series NAME with LABELS; positional, so a label may be called "name" too."""
    return (name, tuple(sorted(labels.items())))


def series(name, labels, value):
    inner = ",".join(f'{k}="{label_value(v)}"' for k, v in labels.items())
    return f"{name}{{{inner}}} {value}"


def render(values):
    return "".join(
        series(name, dict(labels), value) + "\n" for (name, labels), value in sorted(values.items())
    )


def parse(text):
    values = {}
    for line in text.splitlines():
        m = _LINE.match(line)
        if m:
            labels = {
                k: re.sub(r"\\.", lambda e: _UNESCAPE.get(e.group(0), e.group(0)), v)
                for k, v in _PAIR.findall(m.group(2) or "")
            }
            values[key(m.group(1), **labels)] = m.group(3)
    return values
