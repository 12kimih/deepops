"""Colour, glyphs and tables for the cluster's commands, so they never disagree about
what a colour means.

Hue is spent only on meaning (a state, a load, what is yours). How important a plain
value is goes by brightness, on the tone ladder. Output carries no typographic
punctuation (dashes, middle dots, ellipses): separators are spacing and colour, and
placeholders are ASCII. Widths are measured in terminal columns, so a wide character
never breaks alignment. Python 3.9 or newer, standard library only.
"""

import os
import re
import shutil
import sys
import unicodedata
from functools import lru_cache

from . import i18n
from .i18n import tr

# --- Palettes (https://catppuccin.com/palette) ---------------------------------------

PALETTES = {
    "latte": dict(
        rosewater="dc8a78",
        flamingo="dd7878",
        pink="ea76cb",
        mauve="8839ef",
        red="d20f39",
        maroon="e64553",
        peach="fe640b",
        yellow="df8e1d",
        green="40a02b",
        teal="179299",
        sky="04a5e5",
        sapphire="209fb5",
        blue="1e66f5",
        lavender="7287fd",
        text="4c4f69",
        subtext1="5c5f77",
        subtext0="6c6f85",
        overlay2="7c7f93",
        overlay1="8c8fa1",
        overlay0="9ca0b0",
        surface2="acb0be",
        surface1="bcc0cc",
        surface0="ccd0da",
    ),
    "frappe": dict(
        rosewater="f2d5cf",
        flamingo="eebebe",
        pink="f4b8e4",
        mauve="ca9ee6",
        red="e78284",
        maroon="ea999c",
        peach="ef9f76",
        yellow="e5c890",
        green="a6d189",
        teal="81c8be",
        sky="99d1db",
        sapphire="85c1dc",
        blue="8caaee",
        lavender="babbf1",
        text="c6d0f5",
        subtext1="b5bfe2",
        subtext0="a5adce",
        overlay2="949cbb",
        overlay1="838ba7",
        overlay0="737994",
        surface2="626880",
        surface1="51576d",
        surface0="414559",
    ),
    "macchiato": dict(
        rosewater="f4dbd6",
        flamingo="f0c6c6",
        pink="f5bde6",
        mauve="c6a0f6",
        red="ed8796",
        maroon="ee99a0",
        peach="f5a97f",
        yellow="eed49f",
        green="a6da95",
        teal="8bd5ca",
        sky="91d7e3",
        sapphire="7dc4e4",
        blue="8aadf4",
        lavender="b7bdf8",
        text="cad3f5",
        subtext1="b8c0e0",
        subtext0="a5adcb",
        overlay2="939ab7",
        overlay1="8087a2",
        overlay0="6e738d",
        surface2="5b6078",
        surface1="494d64",
        surface0="363a4f",
    ),
    "mocha": dict(
        rosewater="f5e0dc",
        flamingo="f2cdcd",
        pink="f5c2e7",
        mauve="cba6f7",
        red="f38ba8",
        maroon="eba0ac",
        peach="fab387",
        yellow="f9e2af",
        green="a6e3a1",
        teal="94e2d5",
        sky="89dceb",
        sapphire="74c7ec",
        blue="89b4fa",
        lavender="b4befe",
        text="cdd6f4",
        subtext1="bac2de",
        subtext0="a6adc8",
        overlay2="9399b2",
        overlay1="7f849c",
        overlay0="6c7086",
        surface2="585b70",
        surface1="45475a",
        surface0="313244",
    ),
}
FLAVOURS = ("mocha", "macchiato", "frappe", "latte")
DEFAULT_FLAVOUR = "mocha"

# Semantic roles -> palette entries. Callers name the ROLE, never the colour: "this is
# a heading" survives a flavour change, "this is mauve" does not.
ROLES = {
    "text": "text",  # primary values
    "sub": "subtext0",  # secondary values
    "head": "subtext1",  # column headers (bold)
    "muted": "overlay1",  # de-emphasised (totals, pending rows)
    "faint": "overlay0",  # idle, not applicable
    "rule": "surface1",  # rules, bar troughs
    "acc": "mauve",  # section headings
    "part": "blue",  # pool headings, command names
    "node": "subtext1",  # node names
    "self": "lavender",  # yours: your jobs, the QoS you may use
    "ok": "green",  # running, lightly loaded
    "warn": "yellow",  # pending, half loaded
    "hot": "peach",  # suspended, heavily loaded
    "crit": "red",  # failed, saturated, down
    "info": "sky",  # completing, paths and URLs
    "done": "teal",  # completed
}
# The colour of a team (cluster_tools.teams), by its place among the cluster's teams: accents as
# far apart as the palette has them, those next to each other in a list the farthest, for
# ordinary and red-green blind sight alike. A team past the last has none rather than another's.
TEAM_ACCENTS = ("blue", "peach", "green", "pink", "yellow", "mauve", "teal", "rosewater")
TONES = ("text", "sub", "muted", "faint")  # the brightness ladder for plain text


def printable(value):
    """VALUE with every string made safe to print: a control character becomes "?" and
    other whitespace a space. Job names, comments and reasons are anyone's free text, and
    JSON carries an escape sequence in them intact, so a job named ESC]0;... would
    otherwise retitle or clear the terminal of whoever lists it; a line break in a label
    would end a message's line. Done once where each source is read (cluster_tools.slurm,
    cluster_tools.prometheus), every reader of it is covered."""
    if isinstance(value, str):
        if value.isprintable():
            return value
        return "".join(c if c.isprintable() else " " if c.isspace() else "?" for c in value)
    if isinstance(value, dict):
        return {k: printable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [printable(v) for v in value]
    return value


def flavour_name(name):
    """A known flavour for NAME (any case, frappé spelled either way), else None."""
    name = (name or "").lower().replace("é", "e")
    return name if name in PALETTES else None


def rgb(hexcode):
    return tuple(int(hexcode[i : i + 2], 16) for i in (0, 2, 4))


def x256(r, g, b):
    """Nearest xterm-256 index: the better of the 6x6x6 cube and the grey ramp."""
    levels = (0, 95, 135, 175, 215, 255)
    idx = [min(range(6), key=lambda i: abs(c - levels[i])) for c in (r, g, b)]
    cube = [levels[i] for i in idx]
    dc = sum((c - v) ** 2 for c, v in zip((r, g, b), cube))
    gi = max(0, min(23, ((r + g + b) // 3 - 8 + 5) // 10))
    gv = 8 + 10 * gi
    dg = sum((c - gv) ** 2 for c in (r, g, b))
    return 232 + gi if dg < dc else 16 + 36 * idx[0] + 6 * idx[1] + idx[2]


def x16(r, g, b):
    """SGR code of the ANSI colour nearest in HUE. Distance in RGB would send every
    pastel to white; mapping by hue keeps green green on a 16-colour terminal."""
    mx, mn = max(r, g, b), min(r, g, b)
    if 100 * (mx - mn) < 28 * mx:  # unsaturated: a grey
        return 37 if mx + mn >= 340 else 90
    if mx == r:
        h = (60 * (g - b) // (mx - mn) + 360) % 360
    elif mx == g:
        h = 60 * (b - r) // (mx - mn) + 120
    else:
        h = 60 * (r - g) // (mx - mn) + 240
    if h < 30 or h >= 330:
        n = 1  # red
    elif h < 90:
        n = 3  # yellow
    elif h < 150:
        n = 2  # green
    elif h < 210:
        n = 6  # cyan
    elif h < 255:
        n = 4  # blue (mauve, ~267, reads as violet)
    else:
        n = 5  # magenta
    return (90 if mx + mn >= 256 else 30) + n


def sgr(hexcode, depth):
    """The sequence that draws in the colour HEXCODE, or on it (GROUND)."""
    r, g, b = rgb(hexcode)
    if depth == 24:
        return f"\033[38;2;{r};{g};{b}m"
    if depth == 256:
        return f"\033[38;5;{x256(r, g, b)}m"
    return f"\033[{x16(r, g, b)}m"


# --- Width ----------------------------------------------------------------------------


def width(text):
    """Terminal columns TEXT takes: wide East Asian characters count two, combining
    marks none. ASCII text is one column a character: the tables measure every cell many
    times as they fit a width, and the per-character lookup made `usage` spend 0.3 s here."""
    if text.isascii():
        return len(text)
    return _wide_width(text)


@lru_cache(maxsize=4096)
def _wide_width(text):
    w = 0
    for c in text:
        if unicodedata.combining(c):
            continue
        w += 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
    return w


def trunc(text, cols, mark="~"):
    """TEXT cut to COLS columns, the last one a truncation mark when anything was cut."""
    if cols <= 0 or width(text) <= cols:
        return text
    out, used = "", 0
    for c in text:
        cw = width(c)
        if used + cw > cols - width(mark):
            break
        out, used = out + c, used + cw
    return out + mark


# A link: one word, never broken. Broken across lines it is two strings, neither of which
# opens (2026-12-15: the login banner's AI agents link printed as https://<org>.github.io/
# and the rest on the next line); longer than the line, it runs past it, and the
# terminal folds it as one string.
URL = r"[a-z][a-z0-9+.-]*://\S+ ?"


# A comma that groups a number's digits (4,096), which never ends a line: the number
# broken there read as two (2026-12-16: "43/4," and "096" on the next line of `usage`).
GROUPING = r"(?<=\d),(?=\d{3}(?!\d))"
# A slash ends a line only after a name of a path (/home/), not at its root nor within I/O.
_SLASH = r"(?<=[^ ,/]{2})/"
_PART = rf"(?:[^ ,/]|{GROUPING}|(?!{_SLASH})/)"
_WORDS = re.compile(rf"{URL}|{_PART}*(?:(?!{GROUPING}),|{_SLASH})|{_PART}+ ?|[ ]")


def wrap(text, cols):
    """TEXT as lines of at most COLS columns, broken after a space, a comma (not one
    within a number, GROUPING) or the slash after a name of a path; a word longer than a line is cut where the line ends, but a link (URL),
    which stays whole on a line of its own."""
    words, lines, line = _WORDS.findall(text), [], ""
    for word in words:
        if width(line + word.rstrip()) > cols and line.strip():
            lines.append(line.rstrip())
            line = ""
        line += word if line or word.strip() else ""
        while width(line.rstrip()) > cols and not re.fullmatch(URL, line):  # one word longer than a line
            cut, used = 0, 0
            for i, c in enumerate(line):
                if i and used + width(c) > cols:  # one character wider than a line has one to itself
                    break
                cut, used = i + 1, used + width(c)
            lines.append(line[:cut])
            line = line[cut:]
    if line.strip() or not lines:
        lines.append(line.rstrip())
    return lines


def longest_word(text):
    """The width of the longest piece of TEXT no line is broken within (wrap)."""
    return max((width(w.rstrip()) for w in _WORDS.findall(text)), default=0)


def balanced(text, cols):
    """TEXT wrapped at COLS (wrap) and then at the narrowest width that takes no more
    lines and cuts no more words, so no word is left alone on the last."""
    lines, word = wrap(text, cols), longest_word(text)
    while cols > max(1, word) and len(wrap(text, cols - 1)) == len(lines):
        cols -= 1
    return wrap(text, cols)


def duration(seconds, short=True):
    """A duration as Slurm writes one. SHORT is squeue's (M:SS, H:MM:SS, D-HH:MM:SS),
    for elapsed times; otherwise always [D-]HH:MM:SS, as limits are written."""
    days, rest = divmod(int(seconds), 86400)
    h, rest = divmod(rest, 3600)
    m, s = divmod(rest, 60)
    if days:
        return f"{days}-{h:02d}:{m:02d}:{s:02d}"
    if not short:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def span(seconds):
    """A duration as every Korean message says it (one format, never a
    clock-like H:MM:SS): "45분", "5시간", "5시간 12분", "3일 2시간"; "0분" under a minute."""
    minutes = int(seconds) // 60
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return (tr("{days:,}일 {hours}시간") if hours else tr("{days:,}일")).format(days=days, hours=hours)
    if hours:
        return (tr("{hours}시간 {mins}분") if mins else tr("{hours}시간")).format(hours=hours, mins=mins)
    return tr("{mins}분").format(mins=mins)


def size(nbytes):
    """NBYTES in the binary units quotas and df -h use (K, M, G, T, P: powers of 1024),
    to three significant figures: 0, 512B, 1.5K, 20G, 120G, 1.25T."""
    n = float(nbytes)
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024:
            break
        n /= 1024
    else:
        unit = "P"
    if unit == "B":
        return f"{n:.0f}B" if n else "0"
    text = f"{n:.3g}"
    return f"{text if 'e' not in text else f'{n:.0f}'}{unit}"  # 999.6 is 1000, never 1e+03


def count(n, unit="개"):
    """N of UNIT as Korean writes a count, in the user docs too (scripts/docs/site/blocks.py):
    a round figure in 억 and 만, spaced from its unit (1억 5,000만 개, 25만 개), any other with
    commas (244,140개)."""
    n = int(round(n))
    if i18n.current() == i18n.EN_LANG:  # English counts with commas and no counter word
        return f"{n:,}"
    if n < 10_000 or n % 10_000:
        return f"{n:,}{unit}"
    hundred_millions, ten_thousands = divmod(n // 10_000, 10_000)
    parts = ((hundred_millions, "억"), (ten_thousands, "만"))
    return " ".join([f"{figure:,}{word}" for figure, word in parts if figure] + [unit])


def files(n):
    """N files as every message says them: 파일 5,000만 개, 파일 1,234개."""
    return tr("파일 {count}").format(count=count(n))


def pad(text, cols, align="l"):
    gap = " " * max(0, cols - width(text))
    return gap + text if align == "r" else text + gap


def gpu_label(kind):
    """The heading of the GPUs of a type, "" for those of any."""
    return kind.upper() if kind else "ANY"


# --- Theme ----------------------------------------------------------------------------


class Theme:
    """Colours and glyphs for one output stream. Role colours are SGR prefixes, empty
    without colour; paint() wraps a text in one."""

    def __init__(self, flavour=DEFAULT_FLAVOUR, color=True, depth=24, ascii=False, cols=100):
        self.flavour, self.color, self.depth, self.ascii, self.cols = flavour, color, depth, ascii, cols
        palette = PALETTES[flavour]
        self.c = {role: sgr(palette[entry], depth) if color else "" for role, entry in ROLES.items()}
        self.bold, self.reset = ("\033[1m", "\033[0m") if color else ("", "")
        self.c["head"] += self.bold
        if ascii:
            self.g = dict(
                sec="|",
                band="=",
                bar_f="#",
                bar_e="-",
                rule="-",
                self=">",
                tee="|- ",
                end="`- ",
                pipe="|  ",
                gap="   ",
                inf="inf",
                arrow="->",
                check="+",
                cross="x",
            )
        else:
            self.g = dict(
                sec="▎",
                band="═",
                bar_f="█",
                bar_e="░",
                rule="─",
                self="▌",
                tee="├─ ",
                end="└─ ",
                pipe="│  ",
                gap="   ",
                inf="∞",
                arrow="→",
                check="✓",
                cross="✕",
            )
        self.g.update(ell="~", dot="-")  # truncation mark, "no value" placeholder

    def paint(self, style, text):
        """TEXT in STYLE: a role name, a raw SGR prefix, or "" for none."""
        prefix = self.c.get(style, style)
        return f"{prefix}{text}{self.reset}" if prefix and text else text

    def team(self, place):
        """The style of a team's name, by its PLACE among the cluster's teams."""
        accent = TEAM_ACCENTS[place : place + 1]
        return sgr(PALETTES[self.flavour][accent[0]], self.depth) if self.color and accent else "sub"

    def tone(self, step):
        """The role on the brightness ladder: 0 text, 1 sub, 2 muted, 3 faint (and past)."""
        return TONES[min(max(step, 0), len(TONES) - 1)]

    def load(self, used, total):
        """The role for how full something is; the same thresholds in every command."""
        if total <= 0:
            return "faint"
        pct = 100 * used // total
        if pct >= 95:
            return "crit"
        if pct >= 80:
            return "hot"
        if pct >= 50:
            return "warn"
        return "ok" if used > 0 else "faint"

    def bar_pieces(self, used, total, cols, style=None):
        """A utilisation bar of COLS columns as (text, style) pieces, for a Grid cell:
        coloured by load unless STYLE fixes the fill (a share rather than a load). No
        such resource (total 0) is blanks: having none here differs from having none
        left, which an empty trough would claim."""
        if cols <= 0:
            return []
        if total <= 0:
            return [(" " * cols, "")]
        filled = min(cols, (used * cols + total // 2) // total)
        if filled == 0 and used > 0:
            filled = 1  # any use at all must be visible
        return [
            (self.g["bar_f"] * filled, style or self.load(used, total)),
            (self.g["bar_e"] * (cols - filled), "rule"),
        ]

    def bar(self, used, total, cols, style=None):
        """The same bar, painted."""
        return "".join(self.paint(s, x) for x, s in self.bar_pieces(used, total, cols, style))

    def section(self, title, cols, tally=()):
        """A heading with a right-aligned tally of (text, style) items, set apart by
        space and colour rather than a separator glyph."""
        plain = "   ".join(t for t, _ in tally)
        coloured = "   ".join(self.paint(s, t) for t, s in tally)
        head = f"  {self.paint(self.c['acc'] + self.bold, self.g['sec'] + title)}"
        gap = cols - 2 - width(self.g["sec"]) - width(title) - width(plain)
        if gap >= 3 or not tally:
            return f"{head}{' ' * max(gap, 1)}{coloured}"
        # Too narrow for both: the tally goes under the title, wrapped to the width, so
        # the heading never runs past it.
        pieces = [p for i, item in enumerate(tally) for p in ([("   ", "")] if i else []) + [item]]
        return head + "\n" + self.note(pieces, indent=2 + width(self.g["sec"]), hang=0)

    def banner(self, title, cols):
        """A heading one level above section(), over whole parts (each cluster of sq -a):
        a band of the accent colour across the width, the title in it (reverse video, as
        clear on a 16-colour terminal as on a true-colour one); without colour, the title
        in a rule of the band glyph."""
        if self.color:
            text = f" {title}"
            return "  " + self.paint(
                self.c["acc"] + self.bold + "\033[7m", text + " " * max(1, cols - 2 - width(text))
            )
        lead = self.g["band"] * 2
        return f"  {lead} {title} " + self.g["band"] * max(2, cols - 2 - width(lead) - width(title) - 2)

    def rule(self, cols):
        return "  " + self.paint("rule", self.g["rule"] * max(0, cols - 2))

    def note(self, pieces, indent=2, hang=2):
        """A line of free text from (text, style) PIECES, wrapped at spaces to the width,
        each line it runs on to indented HANG columns more; no newline at the end."""
        words = [(w, s) for text, s in pieces for w in re.findall(r"\S+\s*|\s+", text)]
        lines, line, used = [], [], indent
        for w, s in words:
            if line and used + width(w.rstrip()) > self.cols:
                lines.append(line)
                line, used, w = [], indent + hang, w.lstrip()
            if w:
                line.append((w, s))
                used += width(w)
        lines.append(line)
        out = []
        for i, words in enumerate(lines):
            if words:
                words[-1] = (words[-1][0].rstrip(), words[-1][1])
            out.append(" " * (indent + (hang if i else 0)) + "".join(self.paint(s, w) for w, s in words if w))
        return "\n".join(out)


def _terminfo_depth(term, fd):
    """24 or 16 when terminfo says so for TERM, else None. No curses module (a minimal
    Python) or no terminfo entry for TERM is None too; anything else is a bug and raised."""
    try:
        import curses
    except ImportError:
        return None
    try:
        curses.setupterm(term, fd)
    except curses.error:
        return None
    if curses.tigetflag("RGB") > 0 or curses.tigetflag("Tc") > 0:
        return 24
    return 16 if 0 < curses.tigetnum("colors") < 256 else None


def detect(flavour=None, color_when="auto", ascii=False, wide=False, stream=None, env=None):
    """The Theme for STREAM (stdout by default) from the command line and environment.

    Colour: always, never or auto (a terminal, $NO_COLOR unset, $TERM not dumb). Depth:
    24-bit where $COLORTERM or terminfo says so, else 256 unless terminfo reports fewer.
    Glyphs fall back to ASCII without a UTF-8 locale. Width: $COLUMNS, else the
    terminal, else 100; --wide lifts it so every column shows at full width."""
    env = os.environ if env is None else env
    stream = stream or sys.stdout
    tty = stream.isatty()
    if color_when in ("never", "no", "off"):
        color = False
    elif color_when in ("always", "yes", "force"):
        color = True
    else:
        color = tty and not env.get("NO_COLOR") and env.get("TERM", "dumb") != "dumb"

    depth = 24 if env.get("COLORTERM") in ("truecolor", "24bit") else 256
    if color and depth != 24:
        depth = _terminfo_depth(env.get("TERM"), stream.fileno() if tty else -1) or depth

    ctype = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or ""
    ascii = ascii or "utf" not in ctype.lower()

    try:
        cols = int(env.get("COLUMNS", "0"))
    except ValueError:
        cols = 0
    if cols <= 0:
        cols = shutil.get_terminal_size((100, 24)).columns if tty else 100
    if wide:
        cols = 1000
    return Theme(flavour or DEFAULT_FLAVOUR, color, depth, ascii, cols)


# --- Grid: a table of styled cells ----------------------------------------------------


class Grid:
    """A table whose widths follow the plain text, so colour never disturbs alignment.

    row(cells, gutter, prefix, tail): a cell is a (text, style) pair, or a list of them
    for a cell built of differently styled pieces (a figure and its bar); GUTTER is a
    one-column mark ("" for none, or a (text, style) pair); PREFIX tree glyphs before
    the first cell; TAIL a rendered string of tail_width columns after the last.
    rule() and divider() separate groups of rows, and a rule stands under the headers: one
    line at each boundary, so a rule right before a divider, or before another rule, is
    not drawn (_ruled). Free text has no place between rows:
    it breaks the tree lines and the columns a reader follows. Explanations belong in a
    column, a heading's tally, or the command's --help.
    Only single-piece cells are capped by maxw.
    The table fits the theme's width (render()): WRAP names the columns of free text that
    may narrow, their text then running on over more lines, each no narrower than its
    header, WRAP_MIN columns or its longest word (up to WORD_MAX), at the widths that take the
    fewest lines. CLIP, {column: the fewest columns}, are those whose text is cut
    short instead, one after another in that order, a header over them losing what it has in parentheses.
    Too wide even so, or its rows wrapped to more than TALL lines on average, a table goes without
    the columns whose headers DROP names, one after another in that order (TAIL is the tail): a wider window only
    ever adds columns. With all of them gone CLIP's go down to WRAP_MIN; still no room, each row is a record: its first
    cell, then a line for each other column's header and value; a row whose first cell is empty
    goes on with the record above. So no table runs past the width, however narrow.
    GROUPS, [(label, first column, last column)], puts a line above the headers naming
    each run of columns that share a meaning (── A10 ── over its HIGH and LOW), so the
    headers below stay short words; a group is never narrower than its label.
    """

    # A wrapping column narrows to no fewer than WRAP_MIN columns (WORD_MAX keeps a long
    # word from holding it wide); rows that wrap to more than TALL lines on average read
    # better as records.
    WRAP_MIN, WORD_MAX, TALL = 8, 20, 3
    TAIL = "tail"

    def __init__(self, theme, headers, align=None, maxw=None, tail_header="", tail_width=0, groups=(),
                 wrap=(), clip=None, drop=()):  # fmt: skip
        self.t, self.headers = theme, list(headers)
        self.clip = dict(clip or {})
        # DROP by header, those of it the table has; every column of a group's header alike.
        self.drop = [
            c for h in drop for c in ([h] if h == self.TAIL else [i for i, x in enumerate(headers) if x == h])
        ]
        self.wrap = sorted(set(wrap))
        self.groups = [(label, a, b) for label, a, b in groups]
        self.align = list(align or [])
        self.maxw = list(maxw or [])
        self.tail_header, self.tail_width = tail_header, tail_width
        self.rows = []

    def row(self, cells, gutter="", prefix="", tail=""):
        self.rows.append(("row", list(cells), gutter, prefix, tail))

    def rule(self):
        self.rows.append(("rule",))

    def divider(self, label, style):
        """A rule with a label in it, heading a group of rows: ── LABEL ─────."""
        self.rows.append(("divider", label, style))

    def _ruled(self):
        """The rows under the headers' rule, each boundary with one line: the divider
        where a rule meets one, one rule where two meet."""
        rows = [("rule",), *self.rows]
        return [
            r
            for r, after in zip(rows, [*rows[1:], ("",)])
            if r[0] != "rule" or after[0] not in ("rule", "divider")
        ]

    def _pieces(self, cell, col):
        pieces = list(cell) if isinstance(cell, list) else [cell]
        pieces = [(str(text), style) for text, style in pieces]
        cap = self.maxw[col] if col < len(self.maxw) else 0
        if cap and len(pieces) == 1:
            pieces = [(trunc(pieces[0][0], cap, self.t.g["ell"]), pieces[0][1])]
        return pieces

    def _align(self, col):
        return self.align[col] if col < len(self.align) else "l"

    def _cells(self, r):
        n = len(self.headers)
        return [self._pieces(r[1][c] if c < len(r[1]) else ("", ""), c) for c in range(n)]

    def widths(self):
        """The width of each column at the widest cell it holds."""
        widths = [width(h) for h in self.headers]
        for r in self.rows:
            if r[0] == "row":
                for c, pieces in enumerate(self._cells(r)):
                    w = sum(width(t) for t, _ in pieces) + (width(r[3]) if c == 0 else 0)
                    widths[c] = max(widths[c], w)
        for label, a, b in self.groups:
            span = sum(widths[a : b + 1]) + (b - a)
            need = width(label) + 4  # a rule and a space on each side
            # Short of the label: the columns widen in turn, so they stay even.
            for i in range(max(0, need - span)):
                widths[a + i % (b - a + 1)] += 1
        return widths

    def _group_line(self, widths):
        """The labels of the column groups over their columns, blank elsewhere."""
        starts = {a: (label, b) for label, a, b in self.groups}
        g, parts, c = self.t.g["rule"], [], 0
        while c < len(self.headers):
            if c in starts:
                label, b = starts[c]
                span = sum(widths[c : b + 1]) + (b - c)
                inner = f" {label} "
                left = (span - width(inner)) // 2
                parts.append(self.t.paint("rule", g * left) + self.t.paint("head", inner)
                             + self.t.paint("rule", g * (span - width(inner) - left)))  # fmt: skip
                c = b + 1
            else:
                parts.append(" " * widths[c])
                c += 1
        return ("  " + " ".join(parts)).rstrip()

    def _total(self, widths):
        total = 2 + (len(self.headers) - 1) + sum(widths)
        return total + (1 + self.tail_width if self.tail_width else 0)

    def total(self):
        """Columns the table takes at its natural width, from the margin to the end of
        its tail."""
        return self._total(self.widths())

    def _floor(self, c, natural):
        """The narrowest wrapping column C goes."""
        words = [longest_word(x) for r in self.rows if r[0] == "row" for x, _ in self._cells(r)[c]]
        word = min(max(words, default=0), self.WORD_MAX)
        return min(natural, max(width(self.headers[c]), self.WRAP_MIN, word))

    def _without(self, gone):
        """This table without the columns GONE (indices, TAIL)."""
        kept = [c for c in range(len(self.headers)) if c not in gone]
        at = {c: i for i, c in enumerate(kept)}
        groups = [(label, [at[c] for c in range(a, b + 1) if c in at]) for label, a, b in self.groups]
        tail = self.TAIL not in gone
        out = Grid(
            self.t,
            [self.headers[c] for c in kept],
            align=[self._align(c) for c in kept],
            maxw=[self.maxw[c] if c < len(self.maxw) else 0 for c in kept],
            tail_header=self.tail_header if tail else "",
            tail_width=self.tail_width if tail else 0,
            groups=[(label, on[0], on[-1]) for label, on in groups if on],
            wrap=[at[c] for c in self.wrap if c in at],
            clip={at[c]: least for c, least in self.clip.items() if c in at},
        )
        for r in self.rows:
            if r[0] == "row":
                cells = [r[1][c] if c < len(r[1]) else ("", "") for c in kept]
                r = ("row", cells, r[2], r[3], r[4] if tail else "")
            out.rows.append(r)
        return out

    def _fit(self):
        """(the table with as many of its columns as fit, their widths); None where none does."""
        rows = sum(1 for r in self.rows if r[0] == "row")
        for n in range(len(self.drop) + 2):
            grid = self._without(self.drop[:n]) if n else self
            if n > len(self.drop):  # none is left to go without
                grid.clip = {c: min(cols, self.WRAP_MIN) for c, cols in grid.clip.items()}
            widths = grid.fitted()
            if widths and grid._cost({c: widths[c] for c in grid.wrap}, {})[0] <= self.TALL * rows:
                return grid, widths
        return None

    def fitted(self):
        """The column widths that fit the theme's width, the clipped columns narrowed, then the
        wrapping ones; None where even their narrowest does not fit."""
        widths = self.widths()
        while self._total(widths) > self.t.cols:
            narrowed = next((c for c, least in self.clip.items() if widths[c] > least), None)
            if narrowed is None:
                break
            widths[narrowed] -= 1
        floors = {c: self._floor(c, widths[c]) for c in self.wrap if c < len(widths)}
        over = self._total(widths) - self.t.cols
        if over <= 0:
            return widths
        if over > sum(widths[c] - least for c, least in floors.items()):
            return None
        natural = {c: widths[c] for c in floors}
        for _ in range(over):  # what is over, off the column with the most room to give
            widths[max(floors, key=lambda c: widths[c] - floors[c])] -= 1
        # Then room goes from one column to another as long as it makes the rows shorter.
        seen = {}
        best = self._cost({c: widths[c] for c in floors}, seen)
        while True:
            moves = [
                (
                    self._cost({c: widths[c] for c in floors} | {a: widths[a] - n, b: widths[b] + n}, seen),
                    n,
                    a,
                    b,
                )
                for a in floors
                for b in floors
                if a != b
                for n in range(1, min(widths[a] - floors[a], natural[b] - widths[b]) + 1)
            ]
            cost, n, a, b = min(moves, default=(best, 0, 0, 0))
            if cost >= best:
                return widths
            best = cost
            widths[a] -= n
            widths[b] += n

    def _wrapped(self, c, pieces, room):
        """A cell as the lines it takes: a wrapping column's text over as many as it
        needs, any other cell on one, a clipped column's cut to the room."""
        if c in self.clip and len(pieces) == 1:
            return [[(trunc(pieces[0][0], room, self.t.g["ell"]), pieces[0][1])]]
        if c in self.wrap and len(pieces) == 1 and width(pieces[0][0]) > room:
            text, style = pieces[0]
            under = " " * (len(text) - len(text.lstrip()))  # a row under another keeps its indent
            return [[(under + line, style)] for line in balanced(text.lstrip(), max(1, room - len(under)))]
        return [pieces]

    def _stack(self, c, cols, seen):
        """The lines each row's cell of column C takes at COLS columns, kept in SEEN."""
        if (c, cols) not in seen:
            seen[c, cols] = [
                len(self._wrapped(c, self._cells(r)[c], cols - (width(r[3]) if c == 0 else 0)))
                for r in self.rows
                if r[0] == "row"
            ]
        return seen[c, cols]

    def _cost(self, widths, seen):
        """(the lines the rows take with the wrapping columns at WIDTHS, {column: columns}; how
        unevenly, the sum of their squares; the lines of the cells themselves)."""
        stacks = [self._stack(c, cols, seen) for c, cols in widths.items()]
        rows = [max(row) for row in zip(*stacks)]
        return sum(rows), sum(n * n for n in rows), sum(map(sum, stacks))

    def render(self, title, tally=()):
        fit = self._fit()
        return fit[0]._table(title, tally, fit[1]) if fit else self._records(title, tally)

    def _header(self, c, room):
        """The header of column C in ROOM columns: a clipped one's without its parentheses
        where they have no room (NODE(REASON), NODE)."""
        h = self.headers[c]
        return trunc(h.partition("(")[0], room, self.t.g["ell"]) if width(h) > room else h

    def _table(self, title, tally, widths):
        t = self.t
        # A narrow table still leaves its heading's title and tally apart; past the width
        # the tally goes under the title (Theme.section), and the rule spans what is drawn.
        plain = "   ".join(x for x, _ in tally)
        title_w = 2 + width(t.g["sec"]) + width(title)
        heading = title_w + 3 + width(plain)
        if heading > t.cols:
            heading = max(title_w, min(title_w - width(title) + width(plain), t.cols))
        total = max(self._total(widths), heading)

        out = [t.section(title, total, tally)]
        if self.groups:
            out.append(self._group_line(widths))
        head = "  " + " ".join(pad(self._header(c, w), w, self._align(c)) for c, w in enumerate(widths))
        if self.tail_header:
            head += " " + self.tail_header
        out.append(t.paint("head", head.rstrip()))
        for r in self._ruled():
            if r[0] == "rule":
                out.append(t.rule(total))
                continue
            if r[0] == "divider":
                g = t.g["rule"]
                tail = g * max(0, total - width(r[1]) - 6)
                out.append(f"  {t.paint('rule', g * 2)} {t.paint(r[2], r[1])} {t.paint('rule', tail)}")
                continue
            gutter, prefix, tail = r[2], r[3], r[4]
            if isinstance(gutter, tuple):
                gutter = t.paint(gutter[1], gutter[0])
            rooms = [widths[c] - (width(prefix) if c == 0 else 0) for c in range(len(widths))]
            stacks = [self._wrapped(c, pieces, rooms[c]) for c, pieces in enumerate(self._cells(r))]
            for i in range(max(len(st) for st in stacks)):
                line = ((gutter or " ") if i == 0 else " ") + " "
                for c, st in enumerate(stacks):
                    pieces = st[i] if i < len(st) else []
                    if c == 0:
                        line += t.paint("rule", prefix) if i == 0 else " " * width(prefix)
                    gap = " " * max(0, rooms[c] - sum(width(x) for x, _ in pieces))
                    body = "".join(t.paint(style, x) for x, style in pieces)
                    line += (gap + body if self._align(c) == "r" else body + gap) + " "
                out.append(line + tail if tail and i == 0 else line.rstrip())
        return "\n".join(out)

    def _records(self, title, tally):
        """The rows as records, for a width no table fits: each row's first cell, then a
        line for each other column with a value, its header (under its group's label)
        before it."""
        t, cols = self.t, self.t.cols
        group = {c: label for label, a, b in self.groups for c in range(a, b + 1)}
        keys = [f"{group[c]} {h}" if c in group else h for c, h in enumerate(self.headers)]
        keyw = max([width(k) for k in keys[1:]] + [width(self.tail_header)])
        out = [t.section(title, cols, tally)]
        for r in self._ruled():
            if r[0] == "rule":
                out.append(t.rule(cols))
                continue
            if r[0] == "divider":
                g = t.g["rule"]
                tail = g * max(0, cols - width(r[1]) - 6)
                out.append(f"  {t.paint('rule', g * 2)} {t.paint(r[2], r[1])} {t.paint('rule', tail)}")
                continue
            gutter, prefix, tail = r[2], r[3], r[4]
            if isinstance(gutter, tuple):
                gutter = t.paint(gutter[1], gutter[0])
            cells = self._cells(r)
            first = "".join(x for x, _ in cells[0])
            spaces = width(first) - width(first.lstrip())  # a row under another (usage's places)
            lead = width(prefix) + spaces
            room = max(self.WRAP_MIN, cols - 2 - lead)
            heads = [" " * spaces + h for h in wrap(first.lstrip(), room)] if len(cells[0]) == 1 else [first]
            for i, h in enumerate(heads if first.strip() else ()):
                body = (
                    t.paint(cells[0][0][1], h)
                    if len(cells[0]) == 1
                    else "".join(t.paint(s, x) for x, s in cells[0])
                )
                mark = ((gutter or " ") if i == 0 else " ") + " "
                out.append(
                    (mark + (t.paint("rule", prefix) if i == 0 else " " * width(prefix)) + body).rstrip()
                )
            indent = " " * (4 + lead)
            room = max(self.WRAP_MIN, cols - len(indent) - keyw - 2)
            fields = [(keys[c], cells[c]) for c in range(1, len(cells))]
            for key, pieces in fields + ([(self.tail_header, tail)] if tail else []):
                if isinstance(pieces, str):  # the tail, drawn already
                    lines = [pieces.strip()]
                elif not "".join(x for x, _ in pieces).strip():
                    continue
                elif len(pieces) == 1:
                    lines = [t.paint(pieces[0][1], x) for x in wrap(pieces[0][0].strip(), room)]
                else:
                    lines = ["".join(t.paint(s, x) for x, s in pieces)]
                for i, line in enumerate(lines):
                    out.append(
                        f"{indent}{t.paint('head', pad(key if i == 0 else '', keyw))}  {line}".rstrip()
                    )
        return "\n".join(out)
