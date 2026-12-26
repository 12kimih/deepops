"""ldap_replication with directory servers that say the place each case gives them, or nothing."""

import json
import shlex

from judge import Case

A = "20260101000000.000000Z#000000#001#000000"
B = "20260102000000.000000Z#000000#002#000000"
CONFIG = {"uri": "ldapi:///", "suffix": "dc=example,dc=internal", "peers": ["s2.example", "s3.example"], "bind_dn": "cn=replicator,dc=example,dc=internal",
          "password_file": "/etc/deepops/replicator", "ca_file": "/etc/ssl/ca.pem", "textfile": "metrics/ldap.prom"}  # fmt: skip


def at(*stamps, name="contextCSN"):
    return "printf '%s\\n' 'dn: dc=example,dc=internal' " + " ".join(f"'{name}: {s}'" for s in stamps) + "\n"


def cases():
    out = []

    def add(
        name,
        mine=at(A, B),
        second=at(A, B),
        third=at(A, B),
        config=None,
        args=("config.json",),
        files=None,
        **kw,
    ):
        config = CONFIG if config is None else config
        peers = config.get("peers") if isinstance(config, dict) else None
        peers = peers if isinstance(peers, list) else []
        replies = [
            f"{shlex.quote(f'ldap://{peer}')}) {reply};;\n" for peer, reply in zip(peers, (second, third))
        ]
        # The peers are asked at once: each answers by its name, not by its turn.
        made = {"config.json": config if isinstance(config, str) else json.dumps(config),
                "replies/ldapsearch": f'case "${{@: -2:1}}" in\n{"".join(replies)}*) {mine};;\nesac\n'}  # fmt: skip
        out.append(
            Case(
                name,
                "ldap_replication",
                args,
                files={**made, **(files or {})},
                **{"fakes": "operations", "together": True, **kw},
            )
        )

    gone = 'echo "ldap_sasl_bind(SIMPLE): Can\'t contact LDAP server (-1)" >&2; exit 255\n'
    add("all in step")
    add("in another order", second=at(B, A))
    add("a change one lacks", second=at(A), third=at(A, B, A))
    add("a change this one lacks", mine=at(A))
    add("a peer that is off", second=gone)
    add("all peers off", second=gone, third=gone)
    add("this server is off", mine=gone)
    add("no place anywhere", mine=at(), second=at(), third=at(A))
    add("nothing said", mine="", second="", third="")
    add(
        "another spelling",
        mine=at(A, name="CONTEXTCSN"),
        second=at(A, name="contextcsn"),
        third=at(A, name=" contextCSN"),
    )
    add("in base64", mine=at(A, name="contextCSN:"), second=at(A, name="contextCSN:"))
    add(
        "blanks around",
        mine=f"printf 'contextCSN:  {A} \\r\\n'\n",
        second=at(A),
        third=f"printf 'contextCSN:{A}'\n",
    )
    add("an empty place", mine="echo contextCSN:\n", second="echo contextCSN:\n")
    add("an answer with an error", second=at(A, B) + "echo 'a warning' >&2\n", third=at(A, B) + "exit 32\n")
    add("a failure without a word", mine="exit 49\n")
    add("a peer that fails without a word", second="exit 49\n", third="kill -KILL $$\n")
    add("a failure in lines", second="printf ' one\\ntwo\\n ' >&2; exit 1\n")
    add("bytes of no text", mine="printf 'contextCSN: \\xff\\n'\n", second="printf 'contextCSN: \\xfe\\n'\n")
    add("a silent peer", second="exec sleep 40\n", env={"JUDGE_PACE": "10"})
    # Each answers only once the other was asked too.
    waits = "for i in {{1..60}}; do [ -e asked-{0} ] && break; sleep 0.05; done; [ -e asked-{0} ] || exit 1\n"
    add(
        "both peers at once",
        second=": >asked-2\n" + waits.format(3) + at(A, B),
        third=": >asked-3\n" + waits.format(2) + at(A),
    )
    add("no client", fakes="")
    add("one peer", config={**CONFIG, "peers": ["s2.example"]})
    add("odd peers", config={**CONFIG, "peers": ['a"b\\c', "서버"]})
    add("the same peer twice", second=gone, config={**CONFIG, "peers": ["s2.example", "s2.example"]})
    add("a file where the metrics go", files={"metrics": "x"}, uncaught="ldap-replication")
    for args in ((), ("config.json", "x"), ("none.json",), ("--help",)):
        add(f"words: {' '.join(args) or 'none'}", args=args)
    for key in CONFIG:
        add(f"config: no {key}", config={k: v for k, v in CONFIG.items() if k != key})
        add(f"config: an empty {key}", config={**CONFIG, key: type(CONFIG[key])()})
    add("config: all empty", config={k: type(v)() for k, v in CONFIG.items()})
    add("config: peers a text", config={**CONFIG, "peers": "s2"})
    add("config: a key nobody reads", config={**CONFIG, "z": 1, "a": 2})
    add("config: no JSON", config="{")
    return sorted(out, key=lambda case: "silent" in case.name)


BREAKS = [
    ("ldap_replication", "int(bool(mine) and theirs == mine)", "int(theirs == mine)"),
    ("ldap_replication", "theirs == mine)", "theirs >= mine)"),
    ("ldap_replication", "int(theirs is not None)", "int(bool(theirs))"),
    ("ldap_replication", 'line.lower().startswith("contextcsn:")', 'line.startswith("contextCSN:")'),
    ("ldap_replication", 'line.split(":", 1)[1].strip()', 'line.split(":", 1)[1]'),
    ("ldap_replication", "err or rc", "err"),
    ("ldap_replication", 'say("this server", why)', 'say("", why)'),
    ("ldap_replication", 'ThreadPoolExecutor(len(cfg["peers"]))', "ThreadPoolExecutor(1)"),
    ("ldap_replication", '"-ZZ"', '"-Z"'),
    ("ldap_replication", "if rc else (places(out)", "if rc and not out else (places(out)"),
    ("ldap_replication", "return 1  # slapd", "return 0  # slapd"),
    ("ldap_replication", "TIMEOUT = 20", "TIMEOUT = 200"),
]  # fmt: skip
