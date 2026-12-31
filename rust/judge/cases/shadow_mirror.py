"""shadow_mirror with the accounts of a shadow file of each case and the directory its ldapsearch
prints. What ldapmodify was given is in the file `modified`; every hash here is made up."""

import base64
import json
import random

from judge import Case

SUFFIX = "dc=example,dc=internal"
OLD, NEW = "$y$j9T$aaaa$old", "$y$j9T$bbbb$new"
CONFIG = {"uri": "ldapi:///", "suffix": SUFFIX, "logins": ["alice", "bob", "carol", "dan", "erin", "root"]}
SHADOW = f"root:*:1::::::\nalice:{NEW}:20000:0:99999:7:::\nbob:!{OLD}:20000::::::\ncarol:{OLD}:20000::::::\nempty::1::::::\n"


def b64(text):
    return base64.b64encode(text if isinstance(text, bytes) else text.encode()).decode()


def person(login, *hashes, plain=False):
    lines = [f"dn: uid={login},ou=people,{SUFFIX}", f"uid: {login}"]
    lines += [f"userPassword: {h}" if plain else f"userPassword:: {b64(h)}" for h in hashes]
    return "\n".join(lines) + "\n"


OF_ALL = "\n".join(
    (
        person("alice", "{CRYPT}" + OLD),
        person("bob", "{CRYPT}" + OLD),
        person("carol", "{CRYPT}" + OLD),
        person("dan"),
    )
)
MODIFY = "/usr/bin/cat >modified; echo 'modifying entry'\n"


def cases():
    out = []

    def add(
        name,
        found=OF_ALL,
        shadow=SHADOW,
        config=None,
        args=("config.json",),
        search="cat found\n",
        modify=MODIFY,
        **kw,
    ):
        config = CONFIG if config is None else config
        files = {"config.json": config if isinstance(config, str) else json.dumps(config), "found": found, "replies/ldapsearch": search, "replies/ldapmodify": modify}  # fmt: skip
        if shadow is not None:
            files["shadow"] = shadow
        out.append(
            Case(
                name,
                "shadow_mirror",
                args,
                files=files,
                **{"fakes": "operations", "host": ("?path\t/etc/shadow\t{dir}/shadow",), **kw},
            )
        )

    add("one changed, one locked, one the same, one in no file")
    add("each mark taken off", config={**CONFIG, "reset_mark": "pwdReset"})
    add("no mark named", config={**CONFIG, "reset_mark": ""})
    add("nothing to do", person("carol", "{CRYPT}" + OLD))
    add("nobody in the directory", "")
    add("nobody named", config={**CONFIG, "logins": []})
    add("named twice", config={**CONFIG, "logins": ["alice", "alice"]})
    add("in the order of their names", "\n".join(person(n) for n in "zcba"), "".join(f"{n}:{NEW}:1:\n" for n in "bzac"), {**CONFIG, "logins": list("bzac")})  # fmt: skip
    add("two passwords there", person("alice", "{CRYPT}" + NEW, "{CRYPT}" + OLD))
    add("a password in plain LDIF", person("alice", "{CRYPT}" + NEW, plain=True))
    add("another scheme", person("alice", "{SSHA}abc"))
    add("an empty one there and a locked one here", person("bob", ""))
    add("other spellings", f"dn: x\nUID: alice\nUSERPASSWORD:: {b64('{CRYPT}' + OLD)}\n")
    add("two names of one entry", f"dn: x\nuid: zoe\nuid: alice\nuserPassword:: {b64('x')}\n")
    add("an entry without a name", f"dn: x\nuserPassword:: {b64('x')}\n\n" + person("alice"))
    add("the same entry twice", person("alice", "{CRYPT}" + NEW) + "\n" + person("alice"))
    add("a name in base64", f"dn: x\nuid:: {b64('alice')}\n")
    add("a name of no text", "dn: x\nuid:: YWz/Y2U=\n")
    add("base64 with blanks in it", "dn: x\nuid:: YWxp Y2U=\n")
    add("base64 with more after it", "dn: x\nuid:: YWxpY2U=YWxp\n")
    add("lines that are no attributes", "version: 1\n# a comment\nnonsense\n\n" + person("alice"))
    add("ends of lines of another kind", OF_ALL.replace("\n", "\r\n"))
    for hash_ in ("", "!", "*", "!!", "!*", "x", "$", "$1$a$b", "$6$" + "y" * 90, "한글$", " $y$x"):
        add(f"a field {hash_[:8]!r}", person("alice", "{CRYPT}" + OLD), f"alice:{hash_}:1::::::\n")
    add("a shadow file of odd lines", person("alice"), f"\nnothing\nalice:{OLD}\nalice:{NEW}\n:x:\n+::::\n")
    add("an empty shadow file", shadow="")
    add("no shadow file", shadow=None)
    add("a shadow file it may not read")
    add(
        "a Korean login",
        person("김철수"),
        f"김철수:{NEW}:1:\n",
        {**CONFIG, "logins": ["김철수"], "suffix": "dc=한글"},
    )
    add(
        "the search fails",
        search='echo "ldap_sasl_interactive_bind: Can\'t contact LDAP server (-1)" >&2; exit 255\n',
    )
    add("the search is killed", search="kill -KILL $$\n")
    add(
        "the change fails",
        modify="cat >modified; echo 'ldap_modify: Insufficient access (50)' >&2; exit 50\n",
    )
    add("no client", fakes="")
    for args in ((), ("config.json", "x"), ("none.json",)):
        add(f"words: {' '.join(args) or 'none'}", args=args)
    wrong = {
        "no uri": {**CONFIG, "uri": ""}, "nothing": {"uri": "", "suffix": "", "logins": []}, "a login of two words": {**CONFIG, "logins": ["a b", "ok", "a,b", "it's", 5, "", None, "a\nb", ["x"]]},
        "logins an object": {**CONFIG, "logins": {}}, "no logins": {"uri": "x", "suffix": "y"}, "a key nobody reads": {**CONFIG, "x": 1}, "a mark of no name": {**CONFIG, "reset_mark": 5},
    }  # fmt: skip
    for name, config in wrong.items():
        add(f"config: {name}", config=config)
    add("config: no JSON", config="[")
    for seed in range(60):
        r = random.Random(seed)
        people = [f"user{i}" for i in range(r.randint(1, 12))]
        fields = [OLD, NEW, "!" + OLD, "*", "", "$6$z"]
        found = "\n".join(person(p, *["{CRYPT}" + r.choice(fields) for _ in range(r.choice((0, 1, 1, 1, 2)))], plain=r.random() < 0.3) for p in people if r.random() < 0.8)  # fmt: skip
        shadow = "".join(f"{p}:{r.choice(fields)}:1::::::\n" for p in people if r.random() < 0.8)
        add(
            f"made up {seed}",
            found,
            shadow,
            {**CONFIG, "logins": r.sample(people, r.randint(0, len(people)))},
        )
    return out


BREAKS = [
    ("shadow_mirror", 'hash_.startswith("$")', "hash_"),
    ("shadow_mirror", 'f"{{CRYPT}}{hash_}"', 'f"{{crypt}}{hash_}"'),
    ("shadow_mirror", "if login in source and login in have and", "if login in source and"),
    ("shadow_mirror", "for login in sorted(logins)", "for login in logins"),
    ("shadow_mirror", "([source[login]] if source[login] else [])", "[source[login]]"),
    ("shadow_mirror", 'if password:\n            out.append(f"userPassword', 'if True:\n            password = password or ""\n            out.append(f"userPassword'),
    ("shadow_mirror", "        if todo:\n", "        if True:\n"),
    ("shadow_mirror", 'name.lower() == "uid"', 'name == "uid"'),
    ("shadow_mirror", "values.append(value.strip())", "values = [value.strip()]"),
    ("shadow_mirror", "if password and mark:", "if mark:"),
    ("shadow_mirror", 'f"replace: {mark}", "-"', 'f"delete: {mark}", "-"'),
    ("shadow_mirror", 'cfg.get("reset_mark", "")', '""'),
    ("shadow_mirror", 'why = f"exit {e.returncode}"', 'why = f"exit {e.stderr}"'),
    ("shadow_mirror", "        asked = SHADOW\n", ""),
    ("shadow_mirror", '            asked = "ldapmodify"\n', ""),
    ("shadow_mirror", 'out += ["-", ""]', 'out += ["-"]'),
    ("shadow_mirror", 'set(n) & set(" ,=+', 'set(n) & set(",=+'),
]  # fmt: skip
