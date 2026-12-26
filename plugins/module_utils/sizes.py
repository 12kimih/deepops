"""Sizes: the one reading of an amount of bytes in each form a tool takes, and the rule
of a well-formed one. Python 3.9+, standard library only.

A size deepops or a site chooses is binary-round, in binary units: a power of two or the
sum of two neighbouring ones, half as much again (32, 48, 64, 96, 128, 192, 256, 384:
2^a or 2^a + 2^(a-1)), so the figure is as round in bytes, MiB or GiB. Other sums of two
powers are not (130 is 128 + 2, 10 is 8 + 2, 20 is 16 + 4): 128, 8 and 16 or 24 are. A size a
disk, a GPU or an upstream default fixes is written as it is (config_lint's sizes check
names those exceptions).

Each tool has its own form, and some of them spell a binary unit as a decimal one:
Prometheus reads "128GB" as 128 GiB, Docker "10GB" as 10 GiB, rsyslog "1g" as 1 GiB but
"1G" as 10^9 bytes, Kubernetes "100G" as 10^11 bytes and "100Gi" as 100 GiB. FORMS
holds each, its source, and which of its units are decimal (never written).

    FORMS                    {name: Form}, every tool's way of writing a size
    parse(value, form)       VALUE's bytes as FORM's tool reads them (ValueError if none)
    binary_round(n)          whether N bytes is binary-round
    neighbours(n)            the binary-round sizes either side of N bytes
    problems(value, form)    what is wrong with VALUE as a well-formed size in FORM
    text(n, units)           N bytes in the largest exact binary unit ("32G")

Read by config_lint (sizes), the Ansible filters (plugins/filter/byte_sizes.py), the Slurm
accounting spec, and shipped in cluster_tools (roles/cluster_tools_lib vars
_cluster_tools_lib_shared_modules) for the tools that read a size from a config.
"""

import math
import re
from typing import NamedTuple

KiB, MiB, GiB, TiB, PiB, EiB = (2**10 * 1024**i for i in range(6))
BINARY = {"K": KiB, "M": MiB, "G": GiB, "T": TiB, "P": PiB, "E": EiB}
DECIMAL = {"K": 10**3, "M": 10**6, "G": 10**9, "T": 10**12, "P": 10**15, "E": 10**18}
# A value that sets no size: unset, none, or no limit.
NONE = {"", "0", "infinity", "none", "unlimited"}


class Form(NamedTuple):
    """One tool's way of writing a size."""

    reader: str  # the tool and the page that says how it reads a size
    units: dict  # unit as written -> bytes (binary)
    decimal: dict  # unit as written -> bytes, a decimal multiple: refused
    bare: int  # the bytes of a number written without a unit; 0: a unit is required
    fold: bool = False  # the unit is read without regard to case
    percent: bool = False  # a share of the whole ("50%") is also taken
    fractions: bool = True  # a number may have a fraction ("1.5T")


def _spelled(letters, *suffixes):
    """{letter + suffix: its binary multiple} for each of LETTERS and SUFFIXES."""
    return {letter + s: BINARY[letter.upper()] for letter in letters for s in suffixes}


FORMS = {
    # systemd.resource-control(5), journald.conf(5): "suffixed with K, M, G, T, P or E,
    # the base is 1024"; MemoryMax= and the like also take a percentage.
    "systemd": Form(
        "systemd (systemd.resource-control(5), journald.conf(5))",
        {"": 1, "B": 1, **_spelled("KMGTPE", "")},
        {},
        1,
        percent=True,
    ),
    # Docker's go-units RAMInBytes (docker run --memory, --shm-size, daemon.json
    # default-shm-size and builder.gc): k, m, g, t or p, any case, then an optional "b"
    # or "ib", all base 1024: "10GB" is 10 GiB.
    "docker": Form(
        'Docker (go-units RAMInBytes: k, m, g, t, p, base 1024, "b" or "ib" after)',
        {"": 1, "B": 1, **_spelled("KMGTP", "", "B", "IB")},
        {},
        1,
        fold=True,
    ),
    # Prometheus (alecthomas/units ParseBase2Bytes): B, KB, MB, GB, TB, PB, EB, "based on
    # powers-of-2, so 1KB is 1024B"; KiB and the like are read the same.
    "prometheus": Form(
        "Prometheus (B, KB, MB, GB, TB, PB, EB, powers of 2: 128GB is 128 GiB)",
        {"B": 1, **_spelled("KMGTPE", "B", "iB")},
        {},
        0,
        fractions=False,
    ),
    # Kubernetes resource quantities: Ki, Mi, Gi, Ti, Pi, Ei are binary; k, M, G, T, P, E
    # are decimal.
    "kubernetes": Form(
        "Kubernetes (quantities: Ki, Mi, Gi, Ti binary; k, M, G, T decimal)",
        {"": 1, **_spelled("KMGTPE", "i")},
        {"k": 10**3, **{u: DECIMAL[u] for u in "MGTPE"}},
        1,
    ),
    # nginx sizes: k or K, m or M, g or G, base 1024.
    "nginx": Form(
        "nginx (k, m, g in either case, base 1024)",
        {"": 1, **_spelled("KMG", "")},
        {},
        1,
        fold=True,
        fractions=False,
    ),
    # Galera's provider options (galerautils/src/gu_utils.c gu_str2ll): k, m, g, t in
    # either case, base 1024, whole numbers.
    "galera": Form(
        "Galera (wsrep_provider_options: k, m, g, t in either case, base 1024)",
        {"": 1, **_spelled("KMGT", "")},
        {},
        1,
        fold=True,
        fractions=False,
    ),
    # rsyslog (grammar/rainerscript.c doGetSize): lower case k, m, g, t, p, e are base
    # 1024, upper case K, M, G, T, P, E base 1000.
    "rsyslog": Form(
        "rsyslog (k, m, g, t base 1024; K, M, G, T base 1000)",
        {"": 1, **_spelled("kmgtpe", "")},
        {u: DECIMAL[u] for u in "KMGTPE"},
        1,
        fractions=False,
    ),
    # VictoriaLogs' size flags (lib/flagutil/bytes.go): KiB, MiB, GiB, TiB are base 1024,
    # KB, MB, GB, TB base 1000, a number alone bytes.
    "victorialogs": Form(
        "VictoriaLogs (KiB, MiB, GiB, TiB base 1024; KB, MB, GB, TB base 1000)",
        {"": 1, **_spelled("KMGT", "IB")},
        {f"{u}B": DECIMAL[u] for u in "KMGT"},
        1,
        fold=True,
    ),
    # The kernel's memparse (tmpfs size=): k, m, g, t, p, e in either case, base 1024;
    # tmpfs also takes a percentage of the memory.
    "kernel": Form(
        "the kernel (memparse: k, m, g, t, p, e in either case, base 1024)",
        {"": 1, **_spelled("KMGTPE", "")},
        {},
        1,
        fold=True,
        percent=True,
        fractions=False,
    ),
    # dnf.conf(5) "storage size" (bandwidth, throttle): "in bytes by default but can be
    # specified with a unit of storage. Valid units are 'k', 'M', 'G'" (libdnf: base 1024);
    # throttle also a percentage of bandwidth.
    "dnf": Form(
        "dnf (dnf.conf(5) storage size: bytes, or k, M, G, base 1024)",
        {"": 1, "k": KiB, "M": MiB, "G": GiB},
        {},
        1,
        percent=True,
    ),
    # Ansible's human_to_bytes filter: K, M, G, T, P, E with an optional B, base 1024.
    "human_to_bytes": Form(
        "Ansible (human_to_bytes: K, M, G, T, P, E, an optional B, base 1024)",
        {"": 1, "B": 1, **_spelled("KMGTPE", "", "B")},
        {},
        1,
        fold=True,
    ),
    # setquota(8), xfs_quota(8), mmsetquota and cluster_tools.disk_quota: a number of
    # KiB blocks, or K, M, G, T, base 1024.
    "quota": Form(
        "quota limits (setquota, mmsetquota: KiB, or K, M, G, T, base 1024)",
        {"": KiB, **_spelled("KMGT", "")},
        {},
        KiB,
        fractions=False,
    ),
    # Slurm (sacctmgr TRES, slurm.conf memory): MiB, or K, M, G, T, P, E, base 1024.
    "slurm": Form(
        "Slurm (MiB, or K, M, G, T, P, E, base 1024)", {"": MiB, **_spelled("KMGTPE", "")}, {}, MiB, fold=True
    ),
    # What a person types (a data request, a documented limit): a letter of K, M, G, T,
    # P, E in either case, an optional "B" or "iB", always base 1024.
    "people": Form(
        "a size as people write it (120G, 1.5T, 800MiB: base 1024)",
        {"": 1, "B": 1, **_spelled("KMGTPE", "", "B", "IB")},
        {},
        1,
        fold=True,
    ),
    # Whole numbers in one unit, the unit in the setting's name.
    "bytes": Form("a number of bytes", {"": 1}, {}, 1, fractions=False),
    "KiB": Form("a number of KiB", {"": KiB}, {}, KiB, fractions=False),
    "MiB": Form("a number of MiB", {"": MiB}, {}, MiB, fractions=False),
    "GiB": Form("a number of GiB", {"": GiB}, {}, GiB, fractions=False),
}

_VALUE = re.compile(r"\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*")


def _read(value, form):
    """(bytes, unit as written, decimal) of VALUE in FORM, or None for a share or no
    size at all; ValueError when FORM's tool would not read it."""
    f = FORMS[form]
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is not a size")
    text = str(value).strip()
    if text.lower() in NONE:
        return None
    if f.percent and re.fullmatch(r"\d+(\.\d+)?%", text):
        return None
    m = _VALUE.fullmatch(text)
    if not m or ("." in m.group(1) and not f.fractions):
        raise ValueError(f"{value!r} is not a size {f.reader} reads")
    number, unit = m.group(1), m.group(2)
    key = unit.upper() if f.fold else unit
    if key in f.decimal:
        return float(number) * f.decimal[key], unit, True
    if key not in f.units or (not unit and not f.bare):
        raise ValueError(f"{value!r} is not a size {f.reader} reads")
    return float(number) * (f.units[key] if unit else f.bare), unit, False


def parse(value, form="people"):
    """VALUE's bytes as FORM's tool reads them, a whole number (a fraction of a byte
    rounded up, as Slurm does a MiB); 0 for no size. ValueError when the tool would not
    read it, or it is a share ("50%") rather than a size."""
    if isinstance(value, str) and value.strip().endswith("%"):
        raise ValueError(f"{value!r} is a share, not a size")
    read = _read(value, form)
    return 0 if read is None else math.ceil(read[0])


def binary_round(n):
    """Whether N bytes is a power of two or one and a half times one (0 too: no size)."""
    if n != int(n) or n < 0:
        return False
    n = int(n)
    if not n:
        return True
    odd = n >> ((n & -n).bit_length() - 1)
    return odd in (1, 3)


def neighbours(n):
    """(the largest binary-round size at most N, the smallest at least N), in bytes."""
    top = max(int(n), 1).bit_length() + 1
    every = {m * 2**a for a in range(top + 1) for m in (1, 3)}
    return max([x for x in every if x <= n] or [0]), min(x for x in every if x >= n)


def text(n, units="KMGTPE"):
    """N bytes in the largest of UNITS (letters, base 1024) that holds it whole: 32G."""
    n, letter = int(n), ""
    for u in units:
        if n and n % BINARY[u.upper()] == 0:
            letter = u
    return f"{n // BINARY[letter.upper()] if letter else n}{letter}"


def _written(n, unit, form):
    """N bytes written in UNIT of FORM when it holds them whole, else in bytes."""
    f = FORMS[form]
    key = unit.upper() if f.fold else unit
    per = f.units.get(key, f.bare) if unit else f.bare
    return f"{n // per}{unit}" if per and n % per == 0 else f"{n} bytes"


def problems(value, form):
    """What is wrong with VALUE as a well-formed size FORM's tool reads: [] when it is
    one (or sets none, or is a share where the tool takes one)."""
    f = FORMS[form]
    try:
        read = _read(value, form)
    except ValueError as e:
        return [str(e)]
    if read is None:
        return []
    n, unit, decimal = read
    if decimal:
        binary = next((u for u, b in f.units.items() if u and b == BINARY.get(unit.upper())), None)
        return [
            f"{value!r}: {unit} is a decimal unit to {f.reader}"
            + (f"; write the size in {binary}" if binary else "")
        ]
    if not binary_round(n):
        lo, hi = neighbours(n)
        return [
            f"{value!r} is not binary-round (a power of two, or 1.5 times one): "
            f"{_written(lo, unit, form)} or {_written(hi, unit, form)}"
        ]
    return []
