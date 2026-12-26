"""cluster-bot-serve: which service a request over SSH starts, and with what."""

import json
import os

from judge import Case
from trees import fault

# What a service is started with, said by the service itself: a stand-in with no PATH of ours.
SERVICE = '#!/bin/bash\nprintf "%s|" "${0##*/}" "$@"; echo\nunset _ PWD OLDPWD SHLVL\nexport -p\nexit 7\n'

# What a request names, each file of a service by its name: its text.
OFFERED = {
    "bans": {"argv": ["{dir}/service", "serve"]},
    "shared-data": {"argv": ["{dir}/service", "/etc/x.json", "serve", ""], "note": 1},
    "a0-9": {"argv": ["{dir}/service"]},
    "relative": {"argv": ["service", "serve"]},
    "empty": {"argv": []},
    "no-argv": {"command": ["{dir}/service"]},
    "words": {"argv": ["{dir}/service", 5]},
    "text": {"argv": "/bin/sh"},
    "null": {"argv": None},
    "missing": {"argv": ["{dir}/gone"]},
    "Upper": {"argv": ["{dir}/service"]},
    "a" * 33: {"argv": ["{dir}/service"]},
    "offers": {"argv": ["{dir}/service"]},
}
TEXTS = {
    "listed": '["/bin/sh"]',
    "none": "null",
    "broken": '{"argv": [',
    "nothing": "",
    "octets": b'{"argv": ["/bin/\xff"]}',
}
MASKS = (fault("cluster-bot-serve"),)


def offered(directory):
    services = directory / "services"
    services.mkdir(exist_ok=True)
    services.chmod(0o755)
    for name, record in OFFERED.items():
        (services / f"{name}.json").write_text(json.dumps(record).replace("{dir}", str(directory)))
    for name, text in TEXTS.items():
        (services / f"{name}.json").write_bytes(text if isinstance(text, bytes) else text.encode())
    (services / "notes.txt").write_text("no service")
    (services / "\udcff.json").write_text("{}")
    for name, mode in (("group", 0o664), ("others", 0o646), ("private", 0o600), ("unread", 0o000)):
        (services / f"{name}.json").write_text(json.dumps({"argv": [f"{directory}/service", name]}))
        (services / f"{name}.json").chmod(mode)
    (services / "linked.json").symlink_to("bans.json")
    (services / "dangling.json").symlink_to("nowhere")
    (services / "folder.json").mkdir()
    os.mkfifo(services / "pipe.json")
    (services / "theirs.json").write_text((services / "bans.json").read_text())
    (directory / "service").write_text(SERVICE)
    (directory / "service").chmod(0o755)


def roots(directory):
    """Everything there is root's, but for one file."""
    services = directory / "services"
    files = [services, *services.iterdir()]
    return [f"?owner\t{f.lstat().st_ino}\t{4242 if f.name == 'theirs.json' else 0}" for f in files]


def asked(name, request, *only, prepare=offered, host=roots, directory="{dir}/services", **env):
    return Case(name=name, program="bot_serve", args=(directory, *only), fakes="", prepare=prepare, host=host,
                env={"SSH_ORIGINAL_COMMAND": request, **env}, masks=MASKS)  # fmt: skip


def cases():
    found = []
    for name in (*OFFERED, *TEXTS, "group", "others", "private", "unread", "linked", "dangling", "folder", "pipe", "theirs",
                 "gone", "notes", "../bans", "bans.json", "-x", "9a", "a_b", "한글", "ba\nns"):  # fmt: skip
        found.append(asked(f"the service {name!r}", f"{name} list"))
    for number, request in enumerate((
        "bans", "bans unban 203.0.113.7 'two words'", 'bans "a b" \'c"d\' e\\ f "\\$x \\" \\\\"', "bans '' x", "'bans' list",
        " \t bans  list \n", "bans 학습 'é ü' 日本", "bans a;id `id` $(id) | > & * ? ~ # !", "bans 'open", 'bans "open', "bans \\",
        "", "   ", None, "'' x", "bans\nlist", "bans " + "x" * 5000, "bans %+,-./:=@_ a+b a^b", "bans \x1b[31m", "bans 'it'\\''s'",
        "shared-data x", "offers", " offers\n", "offers now", "'offers'", "OFFERS",
    )):  # fmt: skip
        found.append(asked(f"request {number}: {str(request)[:30]!r}", request))
    for number, (request, only) in enumerate((
        ("bans list", ("bans",)), ("bans list", ("shared-data",)), ("bans list", ("shared-data", "bans")), ("offers", ("bans",)),
        ("offers", ("bans", "gone", "relative")), ("offers", ("gone",)), ("", ("bans",)), ("'bans", ("bans",)), (None, ("bans",)),
        ("bans list", ("offers",)), ("bans list", ("Bans",)), ("bans list", ("",)), ("bans list", ("bans", "../x")),
        ("bans list", ("bans\n",)), ("offers", ("bans", "bans")),
    )):  # fmt: skip
        found.append(asked(f"limited {number}: {request!r} to {only}", request, *only))
    found.append(
        Case(name="no directory", program="bot_serve", env={"SSH_ORIGINAL_COMMAND": "bans"}, fakes="")
    )

    def open_to(mode):
        def prepare(at):
            offered(at)
            (at / "services").chmod(mode)

        return prepare

    for mode in (0o775, 0o757, 0o700, 0o1755):
        found.append(asked(f"a directory of mode {mode:o}", "bans list", prepare=open_to(mode)))
        found.append(asked(f"offers of a directory of mode {mode:o}", "offers", prepare=open_to(mode)))
    found += [
        asked("somebody else's directory", "bans list", host=lambda at: [f"owner\t{(at / 'services').stat().st_ino}\t4242"]),
        asked("our own files, and we are nobody", "bans list", host=None),
        asked("a directory that is not there", "bans list", directory="{dir}/none", host=None),
        asked("offers of a directory that is not there", "offers", directory="{dir}/none", host=None),
        asked("a file for a directory", "bans list", directory="{dir}/service", host=None),
        asked("nothing of the caller's environment", "bans list", LC_ALL="ko_KR.UTF-8", BASH_ENV="{dir}/service", IFS="a"),
        asked("a service that cannot be started", "bans list", prepare=_no_script),
    ]  # fmt: skip
    linked = asked("a link for the directory", "bans list", directory="{dir}/link", host=None)
    linked.prepare = lambda at: (offered(at), (at / "link").symlink_to("services"))
    linked.host = lambda at: [f"owner\t{(at / 'link').lstat().st_ino}\t0"]
    return [*found, linked]


def _no_script(at):
    offered(at)
    (at / "service").chmod(0o644)


BREAKS = [
    ("bot_serve", "not isinstance(argv, list)", "False"),
    ("bot_serve", 'record.get("argv") if isinstance(record, dict) else None', 'record.get("argv")'),
    ("bot_serve", 'raise Error(f"not a request: {original!r}: {e}") from None', "raise"),
    ("bot_serve", "stat.S_IWGRP | stat.S_IWOTH", "stat.S_IWOTH"),
    ("bot_serve", "stat.S_IWGRP | stat.S_IWOTH", "stat.S_IWGRP"),
    ("bot_serve", "st.st_uid != owner or", "False or"),
    ("bot_serve", "st = os.lstat(each)", "st = os.stat(each)"),
    ("bot_serve", "((directory, stat.S_ISDIR), (path, stat.S_ISREG))", "((path, stat.S_ISREG),)"),
    ("bot_serve", "return argv, shlex.join(words[1:])", 'return argv, " ".join(words[1:])'),
    ("bot_serve", 'or not os.path.isabs(argv[0])', ""),
    ("bot_serve", "[a-z0-9-]{0,31}", "[a-z0-9-]*"),
    ("bot_serve", "{0,31}\")\n", "{0,31}\", re.I)\n"),
    ("bot_serve", "a != OFFERS for a in args[1:]", "a for a in args[1:]"),
    ("bot_serve", "[n for n in offers(args[0]) if not only or n in only]", "offers(args[0])"),
    ("bot_serve", "if only and (_words", "if False and (_words"),
    ("bot_serve", '"LANG": "C.UTF-8", "SSH_ORIGINAL_COMMAND"', '**os.environ, "SSH_ORIGINAL_COMMAND"'),
    ("bot_serve", "original.strip() == OFFERS", "original == OFFERS"),
    ("bot_serve", "except (Error, OSError, ValueError):\n            pass", "except (Error, ValueError):\n            pass"),
    ("proc", "os.execve(argv[0], list(argv), env)", "os.execve(argv[0], list(argv), {**os.environ, **env})"),
]  # fmt: skip
