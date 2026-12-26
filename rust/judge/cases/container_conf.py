"""container_conf: enroot's and podman's settings as each tool reads them."""

import random

from judge import Case

NAME = "container_conf"
# fmt: off
CONF = "#ENROOT_CACHE_PATH /no\nENROOT_CACHE_PATH = /raid/enroot-cache/user-$(id -u)  \n\tENROOT_DATA_PATH\t/raid/data\nENROOT_EMPTY\nENROOT_EMPTY =\nENROOT_EMPTY  x\nA==b\nB = c = d # e\n =x\nC c\nLAST z"
STORAGE = '# x\nrootless_storage_path = "/no"\n[storage]\ndriver="overlay"\n#rootless_storage_path = "/no"\n rootless_storage_path  =  "/raid/$UID/x" # y\nrootless_storage_path = "/second"\n[storage.options]\nx="y"\n'


def cases():
    out = []

    def add(name, args, **files):
        out.append(Case(name, NAME, args, files={k.replace("__", "/").replace("_", "."): v for k, v in files.items()}, fakes=""))

    for args in ((), ("enroot",), ("enroot", "x"), ("podman",), ("podman", "a", "b"), ("docker", "x"), ("-h",), ("enroot", "none", "A"), ("podman", "none"), ("podman", "."), ("enroot", ".", "A")):
        add(f"called with {' '.join(args) or 'nothing'}", args)
    for key in ("ENROOT_CACHE_PATH", "ENROOT_DATA_PATH", "ENROOT_EMPTY", "A", "B", "C", "LAST", "enroot_cache_path", "", "#ENROOT_CACHE_PATH", "=x"):
        add(f"enroot {key}", ("enroot", "e.conf", key), e_conf=CONF)
    files = {"e_conf": "A \nB 1\n", "e_conf_d__20_conf": "A two\nB 2\n", "e_conf_d__10_conf": "A\nC ten\n", "e_conf_d__9_conf": "A nine\n", "e_conf_d__x": "A x\nD d\n", "e_conf_d___h_conf": "C hidden\n"}
    for key in "ABCD":
        add(f"enroot.conf.d {key}", ("enroot", "e.conf", key), **files)
    add("enroot.conf.d alone", ("enroot", "e.conf", "A"), e_conf_d__20_conf="A two\n")
    add("Windows line ends", ("enroot", "e.conf", "A"), e_conf="A one\r\nB two\r")
    add("odd white space", ("enroot", "e.conf", "A"), e_conf="A\x0bx y\nA \x0b z \x0c\n")
    add("Korean", ("enroot", "e.conf", "길"), e_conf="길 /집/사용자\n")
    for name, text in {"as shipped": STORAGE, "empty": "", "no table": 'rootless_storage_path = "/x"\n', "an empty value": '[storage]\nrootless_storage_path = ""\n', "single quotes": "[storage]\nrootless_storage_path = '/x'\n",
                       "no quotes": "[storage]\nrootless_storage_path = /x\n", "blanks in the table": '[ storage ]\nrootless_storage_path="/x"', "a hash inside": '[storage]\nrootless_storage_path="/x#y"\nrootless_storage_path="/z"\n',
                       "another table after": '[storage]\n[x]\nrootless_storage_path="/x"\n', "more after it": '[storage]\nrootless_storage_path="/x" y\n', "a table of tables": '[[storage]]\nrootless_storage_path="/x"\n', "Korean": '[storage]\nrootless_storage_path="/집"\n'}.items():
        add(f"podman {name}", ("podman", "s.conf"), s_conf=text)
    for seed in range(60):
        r = random.Random(seed)
        if seed % 6:
            text = "\n".join("".join(map(r.choice, (("A", "B", "AB", " A", "#A"), (" ", "\t", " = ", "=", "  ", ""), ("/x", "/y z", '"/q"', "#c", " /w \t", "")))) for _ in range(9))
        else:
            text = "".join(r.choice(("A", "B", "AB", " ", "\t", "=", "\n", "\n", "/x", "#", '"')) for _ in range(60))
        add(f"made up {seed}", ("enroot", "e.conf", r.choice(("A", "B"))), e_conf=text)
        lines = r.choices(('[storage]', "[x]", 'rootless_storage_path="/a"', ' rootless_storage_path = "/b"  ', "#[storage]", 'rootless_storage_path ="" ', "[storage"), (4, 1, 3, 3, 1, 1, 1), k=9)
        add(f"made up storage {seed}", ("podman", "s.conf"), s_conf="\n".join(lines))
    return out


BREAKS = [
    ("container_conf", ".split(\"\\n\")[:-1]", ".split(\"\\n\")"),
    ("container_conf", "if m and m[1] == key and m[2]:", "if m and m[1] == key:"),
    ("container_conf", "sorted(Path(f\"{conf}.d\").glob(\"*.conf\"))", "Path(f\"{conf}.d\").glob(\"20.conf\")"),
    ("container_conf", "(.*?)[ \\t]*\")", "(.*)\")"),
    ("container_conf", "elif table == \"storage\":", "else:"),
    ("container_conf", "line.strip(\"[] \")", "line.strip(\"[]\")"),
    ("container_conf", "line = line.split(\"#\", 1)[0].strip()", "line = line.strip()"),
    ("container_conf", "    if not value:\n        return 1", "    if value is None:\n        return 1"),
    ("container_conf", "([^\"]*)\"', line)", "([^\"]+)\"', line)"),
    ("container_conf", "[ \\t]*=[ \\t]*|[ \\t]+", "[ \\t]*=[ \\t]*"),
]
# fmt: on
