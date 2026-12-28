"""package_copies: which copies go after an upgrade, which stay, and what is said of each."""

import hashlib
import random

from hosts import Host
from judge import Case

NAME = "package_copies"
RECORDS = "/etc/components.fact"
# fmt: off


def md5(text):
    return hashlib.md5(text.encode() if isinstance(text, str) else text).hexdigest()


def host(files, shipped=None, links=None, modes=None, rpm=False, owned=("/etc/owned.dpkg-old",), scripts=""):
    """A host with FILES under /etc; SHIPPED: what each package ships of them."""
    h = Host()
    h.share("/run/net", "/etc/mounted")
    h.put("etc/mounted/a", "x")
    h.put("etc/mounted/a.dpkg-old", "y")
    for path, content in files.items():
        h.put(f"etc/{path}", content)
    for path, target in (links or {}).items():
        h.link(f"etc/{path}", target)
    h.spec["modes"].update({f"etc/{path}": mode for path, mode in (modes or {}).items()})
    h.put(RECORDS[1:], {"items": {"file:/etc/role.conf": 1, "tree:/etc/tree": 1}})
    own = {f"/etc/{path}": digest for path, digest in (shipped or {}).items()}
    if rpm:
        h.put("etc/all", "/etc/hosts\n" + "\n".join(owned) + "\n")
        h.put("etc/files", "".join(f"cn {digest} {path}\n" for path, digest in own.items()) + "c  /etc/none\n g 00 /etc/x\n")
        h.program("rpm", "case \"$1\" in -qal) cat /etc/all;; *) cat /etc/files;; esac\n")
    else:
        h.put("var/lib/dpkg/info/x.list", "/etc\n" + "\n".join(owned) + "\n")
        h.put("var/lib/dpkg/info/x.postinst", scripts)
        h.put("etc/conffiles", "".join(f" {path} {digest}\n" for path, digest in own.items()))
        h.program("dpkg-query", "cat /etc/conffiles\n")
    return h


TEXT = "".join(f"line {n}\n" for n in range(40))
CHANGED = TEXT.replace("line 3\n", "line three\n").replace("line 20\n", "").replace("line 21\n", "a\nb\nc\n") + "end"
ENDS = ("dpkg-dist", "ucf-dist", "rpmnew", "dpkg-old", "ucf-old", "update-old", "curtin.orig", "curtin.old", "rpmsave", "rpmorig", "dpkg-new", "dpkg-bak", "dpkg-tmp", "ucf-new", "bak", "orig", "save", "old")


class Cases(list):
    def add(self, name, h, args=("--records", RECORDS), **more):
        self.append(Case(name, NAME, args, **h.case(**more)))


def cases():
    out = Cases()
    for args in (("-h",), ("x",), ("--records",), ("--root", "/etc/none"), ("--root=/etc/sub/", "--records="), ("--root", "/etc/sub"), ("--rec", "/etc/none")):
        out.add(f"called with {' '.join(args)}", host({"a": "x", "a.dpkg-old": "y", "sub/b": "x", "sub/b.dpkg-old": "z"}), args)
    for rpm in (False, True):
        family = "rpm" if rpm else "dpkg"
        for how, own in (("changed", "mine\n"), ("as shipped", "theirs\n"), ("equal", "x\n")):
            files = {"c.conf": own, **{f"c.conf.{end}": "x\n" for end in ENDS}, "c.conf~": "x\n"}
            out.add(f"{family}: copies of every end beside a file {how}", host(files, {"c.conf": md5("theirs\n")}, rpm=rpm))
        for algorithm in ("sha1", "sha224", "sha256", "sha384", "sha512"):
            out.add(f"{family}: {algorithm}", host({"c": "x", "c.rpmnew": "y"}, {"c": hashlib.new(algorithm, b"x").hexdigest()}, rpm=rpm))
        out.add(f"{family}: a role's file, one of its tree, a package's own copy", host({"role.conf": "a", "role.conf.dpkg-dist": "b", "tree/x": "a", "tree/x.dpkg-dist": "b", "owned": "a", "owned.dpkg-old": "b"}, rpm=rpm))
    out.add("no records", host({"role.conf": "a", "role.conf.dpkg-dist": "b"}), ())
    out.add("copies without their file", host({"a.dpkg-old": "x", "b.dpkg-dist": "x"}))
    out.add("links and directories", host({"a": "x", "real": "x", "b.dpkg-old": "x", "c.dpkg-old/x": "x", "c": "y", "d/x": "x", "d.dpkg-old": "x"}, links={"a.dpkg-old": "real", "b": "real"}))
    h = host({"a": "x", "c.dpkg-old": "x"}, links={"a.dpkg-old": "/run/net/dead/a", "b.dpkg-old": "/run/net/dead/b", "c": "/run/net/directory", "d.dpkg-old": "/run/net/directory"})
    h.dead("/run/net/dead")
    h.put("run/net/directory/x", "x")
    out.add("links into a share that does not answer", h)
    out.add("a copy of a copy", host({"a": "1\n", "a.dpkg-old": "2\n", "a.dpkg-old.dpkg-old": "3\n", "a.dpkg-dist.dpkg-old": "4", "a.dpkg-dist": "1\n"}))
    out.add("what not everyone may read", host({"a": "x", "a.dpkg-old": "y", "b": "x", "b.dpkg-old": "y", "s/c": "x", "s/c.dpkg-old": "y"}, modes={"a": 0o640, "b.dpkg-old": 0o600, "s": 0o750}))
    out.add("binary, empty and Korean", host({"a": b"a\0b", "a.dpkg-old": "y", "b": "", "b.dpkg-old": "y\n", "c": "가\n나\n", "c.dpkg-old": "가\n다\n", "d": b"\xff\n", "d.dpkg-old": b"\xfe\n", "e": "a\r\nb\x0cc\n", "e.dpkg-old": "a\nb\nc", "길 x": "a", "길 x.dpkg-old": "b"}))
    out.add("the same text by other line ends", host({"e": "a\nb\n", "e.dpkg-old": "a\r\nb"}))
    out.add("changes apart and near", host({"a": TEXT, "a.dpkg-old": CHANGED, "b": CHANGED, "b.dpkg-old": TEXT, "c": "", "c.dpkg-old": TEXT, "d": TEXT, "d.dpkg-old": "", "e": "x", "e.dpkg-old": "x\n"}))
    out.add("a difference of many lines", host({"a": "".join(f"{n}\n" for n in range(300)), "a.dpkg-old": "".join(f"{n}x\n" for n in range(300)), "b": "x\n", "b.dpkg-old": "".join(f"{n}\n" for n in range(195))}))
    out.add("in xml and in deep directories", host({"xml/a": "x", "xml/a.dpkg-old": "y", "x/y/z/a": "x", "x/y/z/a.dpkg-old": "y"}))
    h = host({"a": "x", "a.dpkg-old": "y"})
    h.program("dpkg-query", "exit 1\n")
    out.add("a dpkg-query that fails", h)
    h = host({"a": "x", "a.dpkg-old": "y"})
    h.put("var/lib/dpkg/info/x.list", "")
    out.add("a damaged dpkg database", h)
    h = host({"a": "x", "a.dpkg-old": "y"}, rpm=True)
    h.program("rpm", "echo 'error: db5 error' >&2\n")
    out.add("a damaged rpm database", h)
    # Texts whose lines repeat, long enough for the lines that say nothing.
    for seed in range(60):
        r = random.Random(seed)
        words = [f"w{n}" for n in range(r.choice((2, 5, 40)))]
        old = [r.choice(words) for _ in range(r.choice((0, 3, 30, 199, 200, 450)))]
        new = list(old)
        for _ in range(r.randint(0, 12)):
            at = r.randint(0, len(new))
            new[at:at + r.randint(0, 3)] = [r.choice([*words, "new"]) for _ in range(r.randint(0, 4))]
        if r.random() < 0.2:
            r.shuffle(new)
        out.add(f"made up {seed}", host({"a": "\n".join(old), "a.dpkg-old": "\n".join(new) + "\n"}))
    return out


BREAKS = [
    ("package_copies", " or path.endswith(MOVED_AWAY)", ""),
    ("package_copies", 'MOVED_AWAY = (".rpmsave", ".rpmorig")', 'MOVED_AWAY = (".rpmsave", ".rpmorig", ".rpmnew")'),
    ("package_copies", "if package_files.canonical(path) in owned:", "if False:"),
    ("package_copies", "claimed = host_audit.record_claims(records)[0] if records else set()", "claimed = set()"),
    ("package_copies", "    held = host_audit.copy_diffs(found)\n    for path, why in found.items():\n        try:", "    held = {}\n    for path, why in found.items():\n        held.update(host_audit.copy_diffs([path]))\n        try:"),
    ("package_copies", "            os.unlink(path)", "            pass"),
    ("host_audit", "if match.group(\"replaced\"):\n            return", "if match.group(\"replaced\") or match.group(\"offer\"):\n            return"),
    ("host_audit", "        os.path.islink(path)\n        or os.path.islink(beside)\n", "        False\n"),
    ("host_audit", "if not os.stat(path).st_mode & stat.S_IROTH:", "if False:"),
    ("host_audit", "if not os.stat(parent).st_mode & stat.S_IXOTH:", "if False:"),
    ("host_audit", "DIFF_LINES = 200", "DIFF_LINES = 199"),
    ("host_audit", "if b\"\\0\" in f.read(1 << 20):", "if False:"),
    ("host_audit", "64: \"sha256\"", "56: \"sha224\", 64: \"sha256\""),
    ("host_audit", "fromfile=beside,\n                tofile=path,", "fromfile=path,\n                tofile=beside,"),
]
# fmt: on
