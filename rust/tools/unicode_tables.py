#!/usr/bin/python3
"""Write crates/ct-text/src/unicode.rs: what the reference Python says of each character.

    /usr/bin/python3 rust/tools/unicode_tables.py > rust/crates/ct-text/src/unicode.rs

The tables' cells are measured and their names made printable by unicodedata, str.isprintable,
str.isspace and str.isdecimal. A crate's table is another Unicode version's and another
rule's, so ours come from the Python the judge compares with. Run it with that Python
(3.9: rust/PORTING.md, The contract).
"""

import sys
import unicodedata

SETS = (
    ("COMBINING", "characters with a combining class: no column of their own", unicodedata.combining),
    (
        "WIDE",
        "wide and fullwidth characters: two columns",
        lambda c: unicodedata.east_asian_width(c) in ("W", "F"),
    ),
    ("UNPRINTABLE", "what `str.isprintable` refuses", lambda c: not c.isprintable()),
    (
        "WORD",
        "characters of a word (`\\w`): letters and numbers of any script, and `_`",
        lambda c: c.isalnum() or c == "_",
    ),
    ("DECIMAL", "decimal digits of any script, each run of ten from its zero", str.isdecimal),
)


def ranges(test):
    found, start = [], None
    for n in range(0x110000):
        # A surrogate is no character in Rust.
        inside = not 0xD800 <= n <= 0xDFFF and bool(test(chr(n)))
        if inside and start is None:
            start = n
        elif not inside and start is not None:
            found.append((start, n - 1))
            start = None
    return found + ([(start, 0x10FFFF)] if start is not None else [])


print(
    f"//! Written by `tools/unicode_tables.py` from Python {sys.version.split()[0]} (Unicode {unicodedata.unidata_version})."
)
print("//! Never edited by hand.")
for name, what, test in SETS:
    rows = ranges(test)
    print(f"\n/// The {what}.\npub(crate) const {name}: [(u32, u32); {len(rows)}] = [")
    for lo, hi in rows:
        print(f"    (0x{lo:04X}, 0x{hi:04X}),")
    print("];")
