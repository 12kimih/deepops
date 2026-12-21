"""What removing or purging a package would do beyond its own: the one reading of a
package's maintainer scripts that decides whether a run may remove or purge it by itself.

    actions(text, argument, package, kind)  what script TEXT does when dpkg runs it with
                                            ARGUMENT: [{"kind", "targets", "text"}]
    wants(scripts, names)                   the units, paths and users the judgment reads
    plan(names, removing, installed, scripts, facts, reviewed)
        -> {"purge": [name], "held": {name: [reason]}, "refused": {name: [reason]}}

Purging a removed package (dpkg state rc) runs its postrm with "purge" and deletes the
configuration files it still lists; removing an installed one runs its prerm and postrm
with "remove" (Debian Policy 6.6 and 6.8). A script runs whenever that happens, years
after its release too: an OS release upgrade leaves an old database server package removed
beside the one that replaced it, and its postrm stopped the unit the new package runs
(the accounting database was down for three hours, 2026-12-05).

The judgment is an allow-list. Every command the script would run with the argument is
read (a branch on "$1" that cannot be taken is skipped), and each must be one known to
stay within the package's own files, units and data; a command not known, or a word that
cannot be read (a command substitution, a variable set at run time), leaves the step not
proven. Known:

  harmless     the shell's own commands, reads (dpkg-query, grep, ...), debconf, ucf's
               registry, dpkg-maintscript-helper, triggers, index rebuilds (ldconfig,
               depmod, update-initramfs, ...), the kernel's hook directories (run-parts
               /etc/kernel/postrm.d, given the kernel's version), rmdir (empty directories
               only), and the sections dh_python3 and dh_apparmor generate (the package's
               own byte code; the files of its own AppArmor profile once that is gone)
  unit         systemctl, deb-systemd-helper, deb-systemd-invoke, invoke-rc.d,
               update-rc.d or service on a named unit: not shipped by a package that
               stays, and not running unless the package (or another this change takes)
               ships it
  path         rm, unlink, mv, chmod, ..., dpkg-statoverride, a redirection's file: each
               path absent now, or listed by the package (or another this change takes)
               and by none that stays, or under a directory named after the package
               with every directory dpkg lists from there down listed by such packages
               alone (/etc/cups/ssl/server.key of cups-daemon: /etc/cups and
               /etc/cups/ssl listed by cups and cups-daemon), or named after the package (a component holds its
               name, its first word, its words before the version, or the version part)
               by a stem no package that stays carries, and not under /home, /srv,
               /root, /mnt or /media
  alternative  update-alternatives --remove NAME PATH, PATH absent or its own;
               --remove-all also takes other packages' alternatives
  user         deluser, delgroup, userdel or groupdel of a user named after the package
               (as a path is) that runs no process now
  own file     pam-auth-update --remove of a profile the package lists,
               start-stop-daemon --stop --exec of a program it lists
  diversion    dpkg-divert --remove without --package or --local: the calling package's
               own diversion (dpkg-divert(1), DPKG_MAINTSCRIPT_PACKAGE)

Never known: pkill, killall, kill, start-stop-daemon by name, a sourced file other than
debconf's or the LSB init functions, a program the package ships (what it does is not in
the script). Not proven: a removed package stays in rc and is reported; an installed
one's removal is refused. Besides its scripts, a purge is held when a package that stays
declares Replaces, Conflicts or Provides of it (it took over its files, service and
data), or a configuration file it would delete is also a staying package's. REVIEWED:
packages a person cleared after reading their scripts, removed and purged whatever is read.
"""

import fnmatch
import itertools
import re

# A relation field's packages: "a (<< 1), b | c:any, d" names a, b, c and d. The version
# is not weighed: a successor that replaces only older versions still took the role over.
_RELATION = re.compile(r"^\s*([a-z0-9][a-z0-9+.-]*)", re.I)
UNIT_TYPES = ("service", "socket", "timer", "path", "mount", "automount", "target")
_UNIT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@\\-]*")  # whole: fullmatch
# Sections debhelper generates from its own templates whose commands touch only the
# package's own files: dh_python3 (py3clean -p PACKAGE, or rm of the byte code of the .py
# files `dpkg -L PACKAGE` lists) and dh_apparmor (the files named after the package's
# profile, run only once the profile itself is gone).
_GENERATED_OWN = re.compile(
    r"^# Automatically added by (?:dh_python3|dh_apparmor)\b.*?^# End automatically added section$",
    re.M | re.S,
)
# Where people keep their data: never a package's own.
_PEOPLE = ("/home", "/srv", "/root", "/mnt", "/media")
_HARMLESS = set(
    # The shell's own commands and reads.
    ": true false echo printf test [ [[ set exit return shift local export unset readonly wait "
    "type which hash getent id dirname basename cat grep egrep fgrep cut tr sort uniq head tail "
    "wc uname ls stat readlink realpath sleep logger date seq expr pidof pgrep ps tty read "
    "continue break md5sum sha256sum cmp diff ischroot systemd-detect-virt lsb_release "
    "dpkg-query dpkg-architecture linux-check-removal vgcfgbackup "
    # Bookkeeping of the package's own, and indexes rebuilt from what is installed.
    "rmdir mkdir dpkg-maintscript-helper dpkg-trigger ldconfig depmod update-initramfs "
    "update-grub update-mime-database update-desktop-database gtk-update-icon-cache "
    "glib-compile-schemas fc-cache mandb update-ca-certificates install-info update-info-dir "
    "linux-update-symlinks update-perl-sax-parsers update-xmlcatalog update-catalog py3clean "
    "pyclean update-menus update-icon-caches systemd-hwdb update-mime".split()
)
_DEBCONF = "db_"  # debconf's protocol (confmodule): db_get, db_purge, ...
_SOURCED = ("/usr/share/debconf/confmodule", "/lib/lsb/init-functions", "/usr/lib/lsb/init-functions")
_KERNEL_HOOKS = re.compile(r"/etc/kernel/(?:postrm|prerm|postinst|preinst)\.d/?")
_DPKG_READ = {
    "--compare-versions",
    "-s",
    "--status",
    "-L",
    "--listfiles",
    "--print-architecture",
    "--print-foreign-architectures",
    "-l",
    "--list",
    "-S",
    "--search",
    "--get-selections",
    "--assert-multi-arch",
    "--validate-version",
    "--validate-pkgname",
}
_SYSTEMCTL_READ = {
    "daemon-reload",
    "is-active",
    "is-enabled",
    "is-failed",
    "is-system-running",
    "status",
    "show",
    "cat",
    "list-units",
    "list-unit-files",
    "list-dependencies",
    "list-timers",
    "list-sockets",
    "show-environment",
    "get-default",
}
_HELPER_READ = {"was-enabled", "debian-installed", "is-enabled"}
_PROCESS = {"pkill", "killall", "kill", "fuser", "skill"}
_USERS = {"deluser", "delgroup", "userdel", "groupdel"}
# What dpkg sets in a maintainer script's environment that cannot be known beforehand
# (dpkg(1) ENVIRONMENT); a variable the script never sets is otherwise unset.
_DPKG_UNKNOWN = ("DPKG_MAINTSCRIPT_ARCH", "DPKG_RUNNING_VERSION", "?", "$", "!")


def base(name):
    """A package's name without its architecture (libc6:i386 is libc6)."""
    return name.partition(":")[0]


def relation_names(field):
    """The package names a Replaces, Conflicts or Provides field lists."""
    names = set()
    for clause in (field or "").split(","):
        for alternative in clause.split("|"):
            found = _RELATION.match(alternative)
            if found:
                names.add(found.group(1).lower())
    return names


def successors(removed, installed):
    """{removed package: [the installed packages that took it over]}. INSTALLED is
    {name: {"replaces": field, "conflicts": field, "provides": field}}."""
    taken = {}
    for name, fields in installed.items():
        for kind in ("replaces", "conflicts", "provides"):
            for other in relation_names(fields.get(kind)):
                taken.setdefault(other, set()).add(base(name))
    return {
        name: sorted(taken[base(name)] - {base(name)})
        for name in removed
        if taken.get(base(name), set()) - {base(name)}
    }


def stems(name):
    """What a path or a user named after package NAME holds: the name, its first word,
    its words before the version, and the version part (6.8.0-1-generic of
    linux-image-6.8.0-1-generic). Under four characters (a version under six) a stem
    says too little and is left out."""
    name = base(name)
    words = name.split("-")
    cut = next((i for i, w in enumerate(words) if w[:1].isdigit()), len(words))
    found = {name, words[0], "-".join(words[:cut])}
    tail = "-".join(words[cut:])
    return sorted({s for s in found if len(s) >= 4} | ({tail} if len(tail) >= 6 else set()))


# --- Reading a shell script ---------------------------------------------------------------


class Unreadable(Exception):
    """A script this reader cannot follow (an unterminated quote, say)."""


_OPERATORS = (";;&", ";;", ";&", "&&", "||", "|&", ";", "&", "|", "(", ")")
_REDIRECT = re.compile(r"(\d*)(>>|>\||>&|<&|<<<|<<-|<<|<>|&>>|&>|>|<)")


def _closing(text, i, open_, close):
    """The index after the CLOSE that matches an OPEN just before I, quotes respected."""
    depth = 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise Unreadable("an unterminated quote")
            i = end + 1
        elif text[i] == '"':
            i = _double(text, i + 1)
        elif text.startswith(open_, i):
            depth, i = depth + 1, i + len(open_)
        elif text.startswith(close, i):
            depth, i = depth - 1, i + len(close)
            if depth == 0:
                return i
        else:
            i += 1
    raise Unreadable(f"an unterminated {open_}")


def _backquote(text, i):
    """The index of the backquote closing the one just before I."""
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == "`":
            return i
        else:
            i += 1
    raise Unreadable("an unterminated backquote")


def _double(text, i):
    """The index after the double quote closing the string that opened just before I."""
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == '"':
            return i + 1
        elif text.startswith("$((", i):
            i = _closing(text, i + 3, "((", "))")
        elif text.startswith("$(", i):
            i = _closing(text, i + 2, "(", ")")
        elif text[i] == "`":
            i = _backquote(text, i + 1) + 1
        else:
            i += 1
    raise Unreadable("an unterminated double quote")


def _word(text, i):
    """(the raw word starting at I, the index after it)."""
    start = i
    while i < len(text) and text[i] not in " \t\r\n;&|()<>":
        if text[i] == "\\":
            i += 2
        elif text[i] == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise Unreadable("an unterminated quote")
            i = end + 1
        elif text[i] == '"':
            i = _double(text, i + 1)
        elif text.startswith("$((", i):
            i = _closing(text, i + 3, "((", "))")
        elif text.startswith("$(", i):
            i = _closing(text, i + 2, "(", ")")
        elif text.startswith("${", i):
            i = _closing(text, i + 2, "{", "}")
        elif text[i] == "`":
            i = _backquote(text, i + 1) + 1
        else:
            i += 1
    return text[start:i], i


def tokens(text):
    """The script as ("word", raw), ("op", operator), ("redir", operator, raw target) and
    ("nl",) for a line end. A heredoc's body is skipped: its command is judged itself."""
    out, i, heredocs = [], 0, []
    text = text.replace("\\\n", "")
    while i < len(text):
        c = text[i]
        if c == "\n":
            out.append(("nl",))
            i += 1
            for delimiter, tabs in heredocs:
                while i < len(text):
                    end = text.find("\n", i)
                    line, i = (text[i:], len(text)) if end < 0 else (text[i:end], end + 1)
                    if (line.lstrip("\t") if tabs else line) == delimiter:
                        break
            heredocs = []
        elif c in " \t\r":
            i += 1
        elif c == "#":
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif _REDIRECT.match(text, i) and (c in "<>&" or _REDIRECT.match(text, i).group(1)):
            found = _REDIRECT.match(text, i)
            op, i = found.group(2), found.end()
            while i < len(text) and text[i] in " \t":
                i += 1
            target, i = _word(text, i)
            if op in ("<<", "<<-"):
                heredocs.append((re.sub(r"[\"'\\]", "", target), op == "<<-"))
            out.append(("redir", op, target))
        elif any(text.startswith(o, i) for o in _OPERATORS):
            op = next(o for o in _OPERATORS if text.startswith(o, i))
            out.append(("op", op))
            i += len(op)
        else:
            word, i = _word(text, i)
            out.append(("word", word))
    return out


def substitutions(word):
    """The commands of the substitutions in a raw word: $(...) and `...`."""
    found, i, quoted = [], 0, False
    while i < len(word):
        if word[i] == "\\":
            i += 2
        elif word[i] == "'" and not quoted:
            end = word.find("'", i + 1)
            i = len(word) if end < 0 else end + 1
        elif word[i] == '"':
            quoted, i = not quoted, i + 1
        elif word.startswith("$((", i):
            i = _closing(word, i + 3, "((", "))")
        elif word.startswith("$(", i):
            end = _closing(word, i + 2, "(", ")")
            found.append(word[i + 2 : end - 1])
            i = end
        elif word[i] == "`":
            end = _backquote(word, i + 1)
            found.append(word[i + 1 : end].replace("\\`", "`"))
            i = end + 1
        else:
            i += 1
    return found


_VARIABLE = re.compile(r"\$(?:\{([^}]*)\}|([A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]))")
_PARAMETER = re.compile(r"([A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-])(?:(:?[-=+?])(.*))?", re.S)
_LIMIT = 64  # values one word may take before it counts as unreadable
_POSITIONAL = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "@", "*", "#")
_UNSET = object()


def expand(raw, env):
    """The values word RAW can take, or None when it holds what cannot be read here (a
    command substitution, a variable set at run time). Glob characters stay as they are.
    ENV: {name: [values] or None}; a name not in it is unset."""
    parts, i, quoted = [], 0, False
    while i < len(raw):
        c = raw[i]
        if raw.startswith("$(", i) or c == "`":
            return None
        if c == "'" and not quoted:
            end = raw.find("'", i + 1)
            parts.append([raw[i + 1 : end]])
            i = end + 1
        elif c == '"':
            quoted, i = not quoted, i + 1
        elif c == "\\":
            parts.append([raw[i + 1 : i + 2]])
            i += 2
        elif c == "$" and _VARIABLE.match(raw, i):
            found = _VARIABLE.match(raw, i)
            values = _parameter(found.group(1) if found.group(1) is not None else found.group(2), env)
            if values is None:
                return None
            parts.append(values)
            i = found.end()
        else:
            parts.append([c])
            i += 1
    combos = [""]
    for values in parts:
        combos = [c + v for c in combos for v in values]
        if len(combos) > _LIMIT:
            return None
    return sorted(set(combos))


def _unquoted(raw):
    """Whether word RAW holds an expansion outside quotes, which the shell splits into
    words at blanks (an empty one is no word at all)."""
    i, quoted = 0, False
    while i < len(raw):
        if raw[i] == "\\":
            i += 2
            continue
        if raw[i] == "'" and not quoted:
            i = raw.find("'", i + 1) + 1 or len(raw)
            continue
        if raw[i] == '"':
            quoted = not quoted
        elif raw[i] == "$" and not quoted:
            return True
        i += 1
    return False


def fields(raws, env):
    """The words RAWS expand to, each as its values (None: cannot be read), split at
    blanks where the shell splits them."""
    out = []
    for raw in raws:
        values = expand(raw, env)
        if values is None or not _unquoted(raw):
            out.append(values)
            continue
        split = [v.split() for v in values]
        counts = {len(s) for s in split}
        if len(counts) != 1:
            out.append(None)
            continue
        out += [sorted({s[i] for s in split}) for i in range(counts.pop())]
    return out


def _parameter(spec, env):
    found = _PARAMETER.fullmatch(spec)
    if not found:
        return None
    name, op, word = found.groups()
    values = env.get(name, [""])
    if op is None:
        return values
    other = expand(word, env) if word else [""]
    if values is None or other is None:
        return None
    if op in (":-", ":="):
        return sorted({v or o for v in values for o in other})
    if op == ":+":
        return sorted({o if v else "" for v in values for o in other})
    return values if name in env else (other if op in ("-", "=") else [""])


def _test(args):
    """True, False or None (cannot tell) for `test` with the expanded ARGS."""
    if args and args[-1] in (["]"], ["]]"]):
        args = args[:-1]
    for joins, combine in (((["||"], ["-o"]), _or), ((["&&"], ["-a"]), _and)):
        cut = next((i for i, a in enumerate(args) if a in joins), None)
        if cut is not None:
            return combine(_test(args[:cut]), _test(args[cut + 1 :]))
    if args and args[0] == ["!"]:
        inner = _test(args[1:])
        return None if inner is None else not inner
    if len(args) == 3 and args[1] in (["="], ["=="], ["!="]):
        left, right, equal = args[0], args[2], args[1] != ["!="]
        if left is None or right is None:
            return None
        if len(left) == 1 and len(right) == 1:
            return (left == right) == equal
        return None if set(left) & set(right) else not equal
    if len(args) == 2 and args[0] in (["-z"], ["-n"]) and args[1] is not None:
        empty = {v == "" for v in args[1]}
        if len(empty) == 1:
            return empty.pop() == (args[0] == ["-z"])
    return None


def _and(a, b):
    return False if a is False or b is False else (True if a and b else None)


def _or(a, b):
    return True if a is True or b is True else (False if a is False and b is False else None)


class _Reader:
    """Walks one script for one argument, keeping what the shell would know (variables
    with literal values, which branches can run, the functions it defines), and notes the
    actions of every simple command that can run. A function's body is read where it is
    called, with that call's arguments."""

    def __init__(self, package, argument, kind, env=None, functions=None, depth=0):
        self.package, self.argument, self.kind, self.depth = package, argument, kind, depth
        self.env = (
            env
            if env is not None
            else {
                "1": [argument],
                "@": [argument],
                "*": [argument],
                "#": ["1"],
                "0": [f"/var/lib/dpkg/info/{base(package)}.{kind}"],
                "DPKG_ROOT": [""],
                "DPKG_ADMINDIR": ["/var/lib/dpkg"],
                "DPKG_MAINTSCRIPT_PACKAGE": [base(package)],
                "DPKG_MAINTSCRIPT_NAME": [kind],
                **{name: None for name in _DPKG_UNKNOWN},
            }
        )
        self.functions = functions if functions is not None else {}
        self.found, self.seen = [], set()

    def read(self, text):
        self.walk(tokens(text))
        return self

    def child(self):
        """A reader for a command substitution or an eval: the same variables and functions."""
        return _Reader(self.package, self.argument, self.kind, dict(self.env), self.functions, self.depth + 1)

    def set(self, name, values, maybe):
        """Variable NAME takes VALUES (None: cannot be read). MAYBE: set where it is not sure
        to run (a branch whose test cannot be read), so it may keep its earlier values."""
        before = self.env.get(name, [""])
        if values is None or (maybe and before is None):
            self.env[name] = None
        else:
            self.env[name] = sorted(set(values) | (set(before) if maybe else set()))

    def walk(self, toks):
        frames, words, redirs = [], [], []
        state = {
            "connector": None,
            "for": None,
            "case": False,
            "function": None,
            "negate": False,
            "body": None,
        }

        def live():
            return all(f["live"] for f in frames)

        def sure():
            return all(f.get("sure", True) for f in frames)

        def end(op):
            nonlocal words, redirs
            if words or redirs:
                self.command(words, redirs, live(), sure(), frames[-1] if frames else None, state)
            words, redirs, state["negate"] = [], [], False
            state["connector"] = op if op in ("&&", "||") else None

        for tok in toks + [("nl",)]:
            body = state["body"]
            if body is not None:  # a function's body, kept for its calls
                body["depth"] += {("word", "{"): 1, ("word", "}"): -1}.get(tok, 0)
                if body["depth"] == 0:
                    self.functions[body["name"]] = body["toks"]
                    state["body"] = None
                else:
                    body["toks"].append(tok)
                continue
            top = frames[-1] if frames else None
            if top and top["kind"] == "case" and top["state"] == "pattern":
                if tok[0] == "word" and tok[1] == "esac" and not top["patterns"]:
                    frames.pop()
                elif tok[0] == "word":
                    top["patterns"].append(tok[1])
                elif tok == ("op", ")"):
                    values = [expand(p, self.env) for p in top["patterns"]]
                    subject = top["subject"]
                    if subject is None or any(v is None for v in values):
                        top["live"], top["sure"] = not top["matched"], False
                    else:
                        hit = any(fnmatch.fnmatchcase(s, p) for s in subject for v in values for p in v)
                        top["live"], top["sure"] = hit and not top["matched"], len(subject) == 1
                        top["matched"] = top["matched"] or (hit and len(subject) == 1)
                    top["state"], top["patterns"] = "body", []
                continue
            if tok[0] == "word" and not words and not redirs:
                word, loop = tok[1], state["for"]
                if loop is not None and word != "do":
                    if loop["state"] == "name":
                        loop["name"], loop["state"] = word, "named"
                    elif word == "in" and loop["state"] == "named":
                        loop["state"] = "in"
                    elif loop["state"] == "in":
                        loop["words"].append(word)
                    continue
                if state["function"] is not None:
                    if word == "{":
                        state["body"] = {"name": state["function"], "depth": 1, "toks": []}
                        state["function"] = None
                    else:
                        state["function"] = word  # function NAME [()] {
                    continue
                if state["case"]:
                    frames.append({"kind": "case", "live": True, "sure": False, "state": "in", "patterns": [],
                                   "subject": expand(word, self.env), "matched": False})  # fmt: skip
                    state["case"] = False
                    continue
                if top and top["kind"] == "case" and top["state"] == "in" and word == "in":
                    top["state"] = "pattern"
                    continue
                if word == "!":
                    state["negate"] = not state["negate"]
                    continue
                if word in ("if", "while", "until"):
                    frames.append({"kind": word, "live": True, "state": "cond", "decided": False, "cond": []})
                    continue
                if top and top["kind"] == "if" and word in ("then", "elif", "else", "fi"):
                    if word == "then":
                        value = self.condition(top["cond"])
                        top["live"] = value is not False and not top["decided"]
                        top["sure"] = value is True and not top["decided"]
                        top["decided"] = top["decided"] or value is True
                        top["state"] = "body"
                    elif word == "elif":
                        top["state"], top["cond"], top["live"] = "cond", [], not top["decided"]
                    elif word == "else":
                        top["live"], top["sure"] = not top["decided"], False
                    else:
                        frames.pop()
                    continue
                if word == "do":
                    if loop is not None:
                        got = fields(loop["words"], self.env)
                        values = None if None in got else sorted({v for vs in got for v in vs})
                        if not loop["words"]:
                            values = [self.argument]
                        if loop.get("name"):
                            self.set(loop["name"], values, False)
                        state["for"] = None
                    if top and top["kind"] in ("while", "until") and top["state"] == "cond":
                        top["state"], top["sure"] = "body", False
                    else:
                        # A list that expands to no word runs the body not at all.
                        frames.append({"kind": "loop", "live": loop is None or values != [], "sure": False})
                    continue
                if word == "done" and top and top["kind"] in ("loop", "while", "until"):
                    frames.pop()
                    continue
                if word == "esac" and top and top["kind"] == "case":
                    frames.pop()
                    continue
                if word == "case":
                    state["case"] = True
                    continue
                if word == "for":
                    state["for"] = {"state": "name", "words": []}
                    continue
                if word == "function":
                    state["function"] = ""
                    continue
                if word == "{":
                    frames.append({"kind": "group", "live": True})
                    continue
                if word == "}" and top and top["kind"] == "group":
                    frames.pop()
                    continue
            if tok[0] == "word":
                words.append(tok[1])
            elif tok[0] == "redir":
                redirs.append((tok[1], tok[2]))
            elif tok[0] == "op":
                op = tok[1]
                if op in ("&&", "||") and words[:1] == ["[["] and "]]" not in words:
                    words.append(op)  # within [[ ]], a test's own connective
                elif op == "(" and len(words) == 1 and not redirs:  # NAME() {
                    state["function"] = words.pop()
                elif op == ")" and not words and not redirs:
                    continue
                elif op in (";;", ";&", ";;&") and top and top["kind"] == "case":
                    end(op)
                    top["state"], top["live"] = "pattern", True
                else:
                    end(op)
            elif state["for"] is None or state["for"]["state"] == "name":
                end(None)

    def condition(self, cond):
        value = None
        for connector, result in cond:
            value = result if connector is None else (_and if connector == "&&" else _or)(value, result)
        return value

    def call(self, name, args):
        """Read function NAME's body as called with ARGS (expanded words)."""
        if self.depth > 8:
            self.found.append(_unknown(name, "calls nest too deep"))
            return
        saved = {k: self.env.get(k, _UNSET) for k in _POSITIONAL}
        flat = _flat(args)
        for i in range(9):
            self.env[str(i + 1)] = (args[i] if i < len(args) else [""]) if args[i : i + 1] != [None] else None
        self.env["@"] = self.env["*"] = [" ".join(flat)] if flat is not None else None
        self.env["#"] = [str(len(args))]
        self.depth += 1
        try:
            self.walk(self.functions[name])
        finally:
            self.depth -= 1
            for k, v in saved.items():
                if v is _UNSET:
                    self.env.pop(k, None)
                else:
                    self.env[k] = v

    def command(self, words, redirs, live, sure, frame, state):
        if live:
            for word in words + [target for _op, target in redirs]:
                for inner in substitutions(word):
                    sub = self.child()
                    try:
                        sub.walk(tokens(inner))
                    except Unreadable as e:
                        sub.found = [_unknown(f"$({inner.strip()})", str(e))]
                    self.found.extend(sub.found)
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            name, _, value = words[0].partition("=")
            if len(words) == 1 and live:
                self.set(name, expand(value, self.env), not sure)
            words = words[1:]
        if words and words[0] in ("local", "export", "readonly") and live:
            for w in words[1:]:
                name, sep, value = w.partition("=")
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    self.set(name, expand(value, self.env) if sep else self.env.get(name, [""]), not sure)
        if words and words[0] == "read" and live:
            for w in words[1:]:
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", w):
                    self.set(w, None, False)
        result = None
        expanded = fields(words, self.env)
        if expanded and expanded[0] in (["["], ["test"], ["[["]):
            result = _test(expanded[1:])
        elif expanded and expanded[0] in (["true"], [":"]):
            result = True
        elif expanded and expanded[0] == ["false"]:
            result = False
        if live:
            self.found.extend(classify(expanded, words, redirs, self))
            if (
                expanded
                and expanded[0] is not None
                and len(expanded[0]) == 1
                and expanded[0][0] in self.functions
            ):
                self.call(expanded[0][0], expanded[1:])
        if frame is not None and frame.get("state") == "cond":
            negated = state["negate"]
            frame["cond"].append(
                (state["connector"], (None if result is None else not result) if negated else result)
            )


def _unknown(text, why=""):
    return {"kind": "unknown", "targets": [], "text": text, "why": why}


def _flat(expanded):
    """The words as plain strings, or None if one cannot be read or takes several values."""
    if any(values is None or len(values) != 1 for values in expanded):
        return None
    return [values[0] for values in expanded]


def _unit_names(names):
    return [n if "." in n and n.rsplit(".", 1)[1] in UNIT_TYPES else f"{n}.service" for n in names]


def _sed_runs(script):
    """Whether a sed script runs or writes something: an s command's e or w flag, or an
    e or w command."""
    return bool(
        re.search(r"[/,|#!][gIpmM0-9]*[ew](?![A-Za-z])|(?:^|[;{}\n])\s*[0-9$/,!]*\s*[ewW](?:\s|$)", script)
    )


def classify(expanded, raw, redirs, reader):
    """The actions of one simple command that can run: EXPANDED, its words' values; RAW,
    the words as written; REDIRS, its redirections."""
    text = " ".join(raw + [f"{op}{target}" for op, target in redirs])
    text = text if len(text) <= 120 else text[:117] + "..."
    found = []
    for op, target in redirs:
        if op in ("<", "<<", "<<-", "<<<", "<&"):
            continue
        values = expand(target, reader.env)
        if values is None:
            found.append(_unknown(text, f"writes to {target}"))
        elif op in (">&", "&>", "&>>") and all(re.fullmatch(r"\d+|-", v) for v in values):
            continue
        elif not all(v in ("/dev/null", "/dev/stderr", "/dev/stdout", "/dev/tty") for v in values):
            found.append({"kind": "path", "targets": values, "text": text})
    if not expanded:
        return found
    if expanded[0] is None or len(expanded[0]) != 1:
        return found + [_unknown(text, f"{raw[0]} cannot be read")]
    if all(v is not None for v in expanded) and any(len(v) > 1 for v in expanded):
        combos = list(itertools.islice(itertools.product(*expanded), _LIMIT + 1))
        if len(combos) <= _LIMIT:
            out = list(found)
            for combo in combos:
                for a in classify([[w] for w in combo], raw, [], reader):
                    if a not in out:
                        out.append(a)
            return out
    if not expanded[0][0].strip():  # an empty word: the next one is the command
        return found + classify(expanded[1:], raw[1:], [], reader)
    program, args = expanded[0][0].split()[0].rsplit("/", 1)[-1], expanded[1:]
    words = _flat(args)
    plain = [w for w in words or [] if not w.startswith("-")]

    def unknown(why=""):
        return found + [_unknown(text, why)]

    def acts(kind, targets):
        return found + [{"kind": kind, "targets": targets, "text": text}]

    if program in reader.functions or program in _HARMLESS or program.startswith(_DEBCONF):
        return found
    if program == "command" and args and args[0] in (["-v"], ["-V"]):
        return found
    if program in ("command", "env"):  # what runs is the command after it
        rest = list(zip(expanded[1:], raw[1:]))
        while (
            rest
            and rest[0][0] is not None
            and len(rest[0][0]) == 1
            and ("=" in rest[0][0][0] or rest[0][0][0].startswith("-"))
        ):
            rest = rest[1:]
        return found + classify([e for e, _r in rest], [r for _e, r in rest], [], reader)
    if words is None and program not in (
        "rm",
        "unlink",
        "chmod",
        "chown",
        "chgrp",
        "mv",
        "cp",
        "ln",
        "touch",
    ):
        return unknown("a word cannot be read")
    if program in (".", "source"):
        return found if words[:1] and words[0] in _SOURCED else unknown("sources another file")
    if program == "dpkg":
        return found if set(words) & _DPKG_READ else unknown()
    if program == "sed":
        edits = any(w.startswith(("-i", "--in-place")) for w in words)
        return found if not edits and not any(_sed_runs(w) for w in plain) else unknown()
    if program in ("awk", "gawk", "mawk"):
        return found if not any("system" in w or re.search(r"[>|]\s*\"", w) for w in words) else unknown()
    if program == "find":
        return (
            found
            if not {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint"} & set(words)
            else unknown()
        )
    if program == "xargs":
        return found if plain[:1] in (["rmdir"], ["echo"]) else unknown()
    if program == "systemctl":
        if not plain or plain[0] in _SYSTEMCTL_READ:
            return found
        if not plain[1:] or not all(_UNIT_NAME.fullmatch(n) for n in plain[1:]):
            return unknown("a unit name cannot be read")
        return acts("unit", _unit_names(plain[1:]))
    if program in ("deb-systemd-helper", "deb-systemd-invoke"):
        if not plain or plain[0] in _HELPER_READ or not plain[1:]:
            return found
        if not all(_UNIT_NAME.fullmatch(n) for n in plain[1:]):
            return unknown("a unit name cannot be read")
        return acts("unit", _unit_names(plain[1:]))
    if program in ("invoke-rc.d", "update-rc.d", "service"):
        if not plain or not _UNIT_NAME.fullmatch(plain[0]):
            return unknown("a service name cannot be read")
        return acts("unit", _unit_names(plain[:1]))
    if program in ("rm", "unlink", "chmod", "chown", "chgrp", "mv", "cp", "ln", "touch"):
        paths = []
        for i, values in enumerate(args):
            if values is None:
                return unknown(f"{raw[i + 1]} cannot be read")
            paths += [v for v in values if not v.startswith("-")]
        if program in ("chmod", "chown", "chgrp"):
            paths = [p for p in paths if p.startswith("/")]  # the mode or owner is no path
        # dpkg runs a maintainer script in /; a cd before is not known (cd is no harmless
        # command). An empty word names nothing.
        return acts("path", [p if p.startswith("/") else "/" + p for p in paths if p])
    if program == "dpkg-statoverride":
        if "--list" in words:
            return found
        paths = [w for w in plain if w.startswith("/")]
        return acts("path", paths) if "--remove" in words and paths else unknown()
    if program == "update-alternatives":
        if "--remove" in words and len(words) > words.index("--remove") + 2:
            return acts("alternative", [words[words.index("--remove") + 2]])
        if set(words) & {"--display", "--query", "--list", "--get-selections"}:
            return found
        return unknown("acts on other packages' alternatives too")
    if program == "dpkg-divert":
        if {"--list", "--listpackage", "--truename"} & set(words):
            return found
        package = words[words.index("--package") + 1] if "--package" in words[:-1] else base(reader.package)
        return (
            found
            if "--remove" in words and "--local" not in words and package == base(reader.package)
            else unknown()
        )
    if program in ("ucf", "ucfr"):
        return found if {"--purge", "-p"} & set(words) else unknown()
    if program in _USERS:
        return acts("user", plain[:1]) if plain else unknown("a user name cannot be read")
    if program == "pam-auth-update":
        if "--remove" not in words:
            return unknown()
        profiles = [w for w in words[words.index("--remove") + 1 :] if not w.startswith("-")]
        return acts("own", [f"/usr/share/pam-configs/{p}" for p in profiles])
    if program == "start-stop-daemon":
        for flag in ("--exec", "-x"):
            if ({"--stop", "-K"} & set(words)) and flag in words and len(words) > words.index(flag) + 1:
                return acts("own", [words[words.index(flag) + 1]])
        return unknown("stops a process by name")
    if program == "update-binfmts":
        package = words[words.index("--package") + 1] if "--package" in words[:-1] else None
        return found if "--remove" in words and package == base(reader.package) else unknown()
    if program == "dmsetup":
        return found if plain[:1] in (["table"], ["ls"], ["info"], ["status"]) else unknown()
    if program in _PROCESS:
        return unknown("acts on a process")
    if program == "run-parts":
        dirs = [w for w in plain if w.startswith("/")]
        return (
            found if dirs and all(_KERNEL_HOOKS.fullmatch(d) for d in dirs) else unknown("runs other scripts")
        )
    if program in ("eval", "sh", "bash", "dash"):
        body = (
            " ".join(words)
            if program == "eval"
            else (words[1] if words[:1] == ["-c"] and words[1:] else None)
        )
        if body is None:
            return unknown()
        inner = reader.child()
        try:
            inner.walk(tokens(body))
        except Unreadable as e:
            return unknown(str(e))
        return found + inner.found
    return unknown(f"runs {program}")


def actions(text, argument, package, kind="postrm"):
    """What script TEXT (package PACKAGE's KIND) does when dpkg runs it with ARGUMENT:
    [{"kind": unit|path|alternative|user|own|unknown, "targets": [...], "text": command}]."""
    if not (text or "").strip():
        return []
    try:
        return _Reader(package, argument, kind).read(_GENERATED_OWN.sub("", text)).found
    except Unreadable as e:
        return [_unknown("the script", str(e))]


# --- Judging ------------------------------------------------------------------------------

# The scripts each step runs, with their argument.
STEPS = {"remove": (("prerm", "remove"), ("postrm", "remove")), "purge": (("postrm", "purge"),)}


def wants(scripts, names):
    """{"units": [...], "paths": [...], "users": [...]}: what judging NAMES reads of the
    host. SCRIPTS: {name: {"prerm": text, "postrm": text}}."""
    units, paths, users = set(), set(), set()
    for name in names:
        for step in STEPS.values():
            for kind, argument in step:
                for a in actions(scripts.get(name, {}).get(kind, ""), argument, name, kind):
                    if a["kind"] == "unit":
                        units.update(a["targets"])
                    elif a["kind"] in ("path", "alternative", "own"):
                        paths.update(t for t in a["targets"] if t.startswith("/"))
                    elif a["kind"] == "user":
                        users.update(a["targets"])
    return {"units": sorted(units), "paths": sorted(paths), "users": sorted(users)}


def _named(path, name, staying):
    """Whether PATH is named after package NAME by a stem no staying package carries."""
    parts = [p for p in path.split("/") if p]
    parts = parts[1:] or parts  # not the top directory (/etc, /var)
    return any(
        any(stem in part for part in parts) and not any(stem in s for s in staying) for stem in stems(name)
    )


def _in_own_directory(above, name, own):
    """Whether, going up ABOVE (the listed directories over a path, nearest first, each
    {"dir", "owners"}), a directory named after package NAME comes before any that a
    package outside OWN lists."""
    for d in above:
        if not {base(o) for o in d["owners"]} <= own:
            return False
        if any(s in d["dir"].rsplit("/", 1)[-1] for s in stems(name)):
            return True
    return False


def verdict(name, action, own, staying, facts):
    """(why, owned) when ACTION of package NAME is not proven its own, or None. OWNED: it
    acts on what a staying package (or someone else) has: a unit one ships or the host
    runs, a path one lists, people's data; otherwise the action is not known. OWN: the
    packages whose files and units count as NAME's (itself and every other package this
    change takes); STAYING: the names of the packages that stay; FACTS: as plan takes them."""
    kind, targets, text = action["kind"], action["targets"], action["text"]
    if kind == "unknown":
        why = f" ({action['why']})" if action.get("why") else ""
        return f"`{text}` is not known to stay within its own{why}", False
    if kind == "unit":
        for unit in targets:
            seen = facts.get("units", {}).get(unit)
            if not seen or unit in facts.get("callers", ()):
                continue  # not on the host, or the caller's own (plan: CALLERS)
            owners = {base(o) for o in seen.get("owners", [])}
            if owners - own:
                return f"`{text}` acts on {unit}, which {', '.join(sorted(owners - own))} ships", True
            if seen.get("active") and not owners & own:
                return f"`{text}` acts on {unit}, which runs and is not its own", True
        return None
    if kind == "user":
        if targets[0] in facts.get("running", ()):
            return f"`{text}`: user {targets[0]} runs processes", False
        if not _named("/x/" + targets[0].lstrip("_"), name, staying):
            return f"`{text}`: user {targets[0]} is not named after it", False
        return None
    for path in targets:
        if not path.startswith("/"):
            return f"`{text}`: {path} is not an absolute path", False
        seen = facts.get("paths", {}).get(path, {"exists": True, "owners": []})
        owners = {base(o) for o in seen.get("owners", [])}
        if owners - own:
            return f"`{text}` touches {path}, which {', '.join(sorted(owners - own))} lists", True
        if not seen.get("exists", True) or owners & own:
            continue
        if any(path == p or path.startswith(p + "/") for p in _PEOPLE):
            return f"`{text}` touches {path}, where people keep their data", True
        if kind in ("own", "alternative"):
            return f"`{text}`: {path} is not its own file", False
        if _in_own_directory(seen.get("above", []), name, own):
            continue
        if not _named(path, name, staying):
            return f"`{text}` touches {path}, which is not named after it", False
    return None


def judge(name, scripts, step, own, staying, facts):
    """[(reason, owned)] for what STEP ("remove" or "purge") of package NAME does that is
    not proven its own (verdict)."""
    reasons = []
    for kind, argument in STEPS[step]:
        for a in actions(scripts.get(name, {}).get(kind, ""), argument, name, kind):
            found = verdict(name, a, own, staying, facts)
            if found and (f"its {kind}: {found[0]}", found[1]) not in reasons:
                reasons.append((f"its {kind}: {found[0]}", found[1]))
    return reasons


def plan(names, removing, installed, scripts, facts, reviewed=(), callers=()):
    """What a change may do. NAMES: the packages to purge (in rc now, or removed by this
    change). REMOVING: those of NAMES installed now, removed first. INSTALLED: {name: its
    relation fields} for every installed package, REMOVING's too. SCRIPTS: {name:
    {"prerm": text, "postrm": text}}. FACTS: {"units": {unit or alias: {"active": bool,
    "owners": [packages shipping its file]}}, "paths": {path: {"exists": bool, "owners":
    [packages listing it or what is under it], "above": [{"dir": each directory above it
    that a package lists, nearest first, "owners": [those packages]}]}}, "conffiles": {name: {path: [other
    packages listing it]}}, "running": [users running a process], "kept": {path: [deepops
    components that stay and write it]}}. REVIEWED: packages a
    person cleared. CALLERS: the units of the role that asks for the change (its own unit
    file, not a package's) which the packages' scripts may stop: that role starts them
    again, or reboots the host (a driver switch: the old driver's prerm stops the
    persistence daemon whose unit roles/nvidia_driver writes).

    {"purge": [names whose purge is proven their own], "held": {name: [reasons]} (left in
    rc), "refused": {name: [reasons]} (an installed package whose removal would act on
    what a staying package has: neither removed nor purged), "unjudged": {name: [reasons]}
    (an installed package whose removal runs what is not known; removed, and reported)}.
    A removal runs the package's current scripts, coherent with what is installed beside
    it (Debian Policy 7: a removal never breaks another package); a purge may run one from
    a release long gone, so only a purge proven its own is made."""
    removing = {base(n) for n in removing}
    staying = {n: f for n, f in installed.items() if base(n) not in removing}
    staying_names = {base(n) for n in staying}
    took = successors(names, staying)
    cleared = {base(n) for n in reviewed}
    own = removing | {base(n) for n in names}
    facts = {**facts, "callers": set(callers)}
    out = {"purge": [], "held": {}, "refused": {}, "unjudged": {}}
    for name in sorted(names):
        if base(name) in removing and base(name) not in cleared:
            found = judge(name, scripts, "remove", own, staying_names, facts)
            if any(owned for _why, owned in found):
                out["refused"][name] = [why for why, owned in found if owned]
                continue
            if found:
                out["unjudged"][name] = [why for why, _owned in found]
        reasons = (
            [f"{', '.join(took[name])} replaced it (Replaces, Conflicts or Provides)"]
            if took.get(name)
            else []
        )
        reasons += [why for why, _owned in judge(name, scripts, "purge", own, staying_names, facts)]
        for path, owners in sorted((facts.get("conffiles", {}).get(name) or {}).items()):
            if {base(o) for o in owners} - own:
                reasons.append(f"its configuration file {path} is also {', '.join(owners)}'s")
            if path in (facts.get("kept") or {}):
                reasons.append(
                    f"its configuration file {path} is written by {', '.join(facts['kept'][path])}, which stays"
                )
        if reasons and base(name) not in cleared:
            out["held"][name] = reasons
        else:
            out["purge"].append(name)
    return out
