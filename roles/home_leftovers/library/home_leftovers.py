#!/usr/bin/python3
"""Remove from people's homes what a retired login script or installer left there, by
rule, only where it is exactly what the generator wrote.

A rule names, under each person's home (paths relative to it):

    files    whole files that go when they are the generator's: `key_comment` (an SSH
             public key line, or an OpenSSH private key without a passphrase, whose
             comment is exactly this; `key_types` the key types it may be) or `text`
             (a regular expression the whole file matches)
    lines    lines of a file that go: each line the regular expression `line` matches
             whole
    blocks   marked blocks of a file that go: from each line `begin` matches, the text
             `text` matches from there (the block as generated, nothing else), and with
             `names` only a block holding one of these strings (a path it names)

`with` (files and lines) keeps an entry while the named file of the rule stays: a key's
public half and the line that authorizes it go with the key. `unless_named_in` (files)
keeps a file while one of these files still names it after the edits (a person who
pointed another host at the key keeps it); each is an SSH client config read with the
files its Include lines name, as ssh_config(5) does (relative to ~/.ssh, globs, ~/),
since a key is as often named in an included file as in the config itself. `remove_empty` (lines and blocks) removes a
file nothing but blank lines is left of: the generator created it.

Whatever differs from the generator's form stays as it is and is reported (a person who
edited a block keeps it), as does a path that is not a regular file, a file with other
hard links, or one that is not the person's.

Each person's files are read and written by a process of their own (their UID, GID and
groups), never by root: no link in a home leads root anywhere, and what is written is
theirs as before. An edit is a new file beside the old one with its mode and group,
renamed over it only if the old one has not changed since it was read. The removal
record (`record`, JSON lines, root's alone) has per person and path what went: the
lines and blocks themselves (to put back), and of a whole file its digest alone (a key
is a secret). Check mode reads only.
"""

import difflib
import glob
import hashlib
import json
import os
import pwd
import re
import stat
import struct
import base64
import tempfile
import time

from ansible.module_utils import deepops_diff
from ansible.module_utils.basic import AnsibleModule

KINDS = ("files", "lines", "blocks")
KEYS = {
    "files": {"path", "key_comment", "key_types", "text", "with", "unless_named_in"},
    "lines": {"path", "line", "with", "remove_empty"},
    "blocks": {"path", "begin", "text", "names", "remove_empty"},
}
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
LIMIT = 1 << 20  # a dotfile larger than this is no generator's


class RuleError(ValueError):
    pass


def check_rules(rules):
    """RULES with their expressions compiled, or RuleError naming the first fault."""
    out, names = [], set()
    for rule in rules:
        name = rule.get("name")
        if not name or name in names:
            raise RuleError(f"each rule needs a name of its own: {name!r}")
        names.add(name)
        unknown = set(rule) - {"name", *KINDS}
        if unknown:
            raise RuleError(f"{name}: unknown keys {sorted(unknown)}")
        done = {"name": name}
        for kind in KINDS:
            done[kind] = []
            for entry in rule.get(kind) or []:
                bad = set(entry) - KEYS[kind]
                path = entry.get("path", "")
                if bad:
                    raise RuleError(f"{name}: {kind} entry {path!r}: unknown keys {sorted(bad)}")
                if not path or path.startswith("/") or ".." in path.split("/"):
                    raise RuleError(f"{name}: {kind} path {path!r} is not a path inside the home")
                e = dict(entry)
                if kind == "files":
                    if ("key_comment" in e) == ("text" in e):
                        raise RuleError(f"{name}: file {path}: key_comment or text, one of them")
                    if "text" in e:
                        e["text"] = re.compile(e["text"], re.S)
                elif kind == "lines":
                    e["line"] = re.compile(e["line"])
                else:
                    e["begin"] = re.compile(e["begin"], re.M)
                    e["text"] = re.compile(e["text"])
                done[kind].append(e)
        out.append(done)
    return out


INCLUDE = re.compile(r"^\s*include(?:\s*=\s*|\s+)(.+?)\s*$", re.I | re.M)
DEPTH = 16  # ssh_config(5) stops at this many nested Includes


def ssh_includes(text, home):
    """Paths under HOME (relative to it) that the Include lines of TEXT, an SSH client
    config of the person whose home it is, name: a relative one under ~/.ssh, ~/ the
    home, globs expanded. Paths outside the home are not followed."""
    out = []
    for args in INCLUDE.findall(text or ""):
        for arg in args.split():
            arg = arg.strip("\"'")
            if arg.startswith("~/"):
                arg = os.path.join(home, arg[2:])
            elif not os.path.isabs(arg):
                arg = os.path.join(home, ".ssh", arg)
            for full in sorted(glob.glob(arg)) or [arg]:
                rel = os.path.relpath(os.path.normpath(full), home)
                if not rel.startswith(".."):
                    out.append(rel)
    return out


def with_includes(rule, home, read):
    """RULE with each entry's unless_named_in extended by the files those configs
    Include (nested, as ssh does); READ(path) gives a path's bytes or None."""
    entries = []
    for e in rule["files"]:
        if not e.get("unless_named_in"):
            entries.append(e)
            continue
        seen, todo = list(e["unless_named_in"]), list(e["unless_named_in"])
        for _ in range(DEPTH):
            nxt = []
            for path in todo:
                data = read(path)
                text = _text(data) if isinstance(data, bytes) else None
                nxt += [p for p in ssh_includes(text, home) if p not in seen]
            seen += list(dict.fromkeys(nxt))
            todo = nxt
            if not todo:
                break
        entries.append({**e, "unless_named_in": seen})
    return {**rule, "files": entries}


def rule_paths(rule):
    """Every path RULE reads, in order, each once."""
    paths = []
    for kind in KINDS:
        for e in rule[kind]:
            paths += [e["path"], *([e["with"]] if e.get("with") else []), *(e.get("unless_named_in") or [])]
    return list(dict.fromkeys(paths))


def _string(blob, at):
    n = struct.unpack(">I", blob[at : at + 4])[0]
    return blob[at + 4 : at + 4 + n], at + 4 + n


def key_comment(data):
    """(key type, comment) of DATA, an SSH public key line or an OpenSSH private key
    without a passphrase; None for anything else (an encrypted key says nothing)."""
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        return None
    lines = text.splitlines()
    if len(lines) == 1 and text.endswith("\n"):
        parts = lines[0].split(" ", 2)
        return (parts[0], parts[2]) if len(parts) == 3 else None
    if (
        not lines
        or lines[0]
        != "-----BEGIN OPENSSH PRIVATE KEY-----"  # sensitive-guard: allow (the header it looks for)
        or lines[-1] != "-----END OPENSSH PRIVATE KEY-----"
    ):
        return None
    try:
        blob = base64.b64decode("".join(lines[1:-1]), validate=True)
        if not blob.startswith(b"openssh-key-v1\0"):
            return None
        cipher, at = _string(blob, 15)
        _, at = _string(blob, at)  # kdf
        _, at = _string(blob, at)  # kdf options
        if cipher != b"none" or struct.unpack(">I", blob[at : at + 4])[0] != 1:
            return None
        _, at = _string(blob, at + 4)  # the public key
        private, _ = _string(blob, at)
        kind, at = _string(private, 8)  # after the two check numbers
        # The private fields of each type before the comment (PROTOCOL.key, sshkey.c).
        fields = {b"ssh-rsa": 6, b"ssh-ed25519": 2, b"ssh-dss": 5}.get(kind)
        if fields is None and kind.startswith(b"ecdsa-sha2-"):
            fields = 3
        if fields is None:
            return None
        for _ in range(fields):
            _, at = _string(private, at)
        comment, _ = _string(private, at)
        return kind.decode(), comment.decode("utf-8")
    except (ValueError, struct.error, UnicodeDecodeError):
        return None


def _names(text, path):
    return re.search(r"(?<![\w.-])" + re.escape(path) + r"(?![\w.-])", text) is not None


def _text(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def judge(rule, found):
    """What RULE takes from one home. FOUND: {path: bytes, or None where nothing is, or a
    string saying why the path is not looked into}. Returns {"remove": {path: (why,
    [removed text] or None for a whole generated file)}, "edit": {path: (new text,
    [removed text])}, "kept": {path: why}}. An entry's `with` names a file the rule lists
    before it."""
    remove, edit, kept = {}, {}, {}
    texts = {}

    def current(path):
        if path in edit:
            return edit[path][0]
        if path not in texts:
            data = found.get(path)
            texts[path] = _text(data) if isinstance(data, bytes) else None
        return texts[path]

    def empty_goes(path, entry, new):
        if entry.get("remove_empty") and not new.strip():
            remove[path] = ("nothing else left in it", edit.pop(path)[1])

    for e in rule["blocks"]:
        path, data = e["path"], found.get(e["path"])
        if isinstance(data, str):
            kept[path] = data
            continue
        text = current(path)
        if data is None or text is None:
            if data is not None:
                kept[path] = "not text"
            continue
        out, gone, at = [], [], 0
        for start in (m.start() for m in re.finditer(r"(?m)^", text)):
            if start < at or not e["begin"].match(text, start):
                continue
            m = e["text"].match(text, start)
            if m and (not e.get("names") or any(n in m.group(0) for n in e["names"])):
                out.append(text[at:start])
                gone.append(m.group(0))
                at = m.end()
            elif not m:
                kept[path] = "a block differs from the generated one"
        if gone:
            new = "".join(out) + text[at:]
            edit[path] = (new, (edit.get(path, (None, []))[1]) + gone)
            empty_goes(path, e, new)

    for e in rule["files"]:
        path, data = e["path"], found.get(e["path"])
        if data is None:
            continue
        if isinstance(data, str):
            kept[path] = data
            continue
        if "text" in e:
            ours = e["text"].fullmatch(_text(data) or "") is not None
        else:
            key = key_comment(data)
            ours = (
                key is not None and key[1] == e["key_comment"] and key[0] in (e.get("key_types") or [key[0]])
            )
        if not ours:
            kept[path] = "differs from the generated one"
            continue
        if e.get("with") and found.get(e["with"]) is not None and e["with"] not in remove:
            kept[path] = f"{e['with']} stays"
            continue
        named = [
            p for p in e.get("unless_named_in") or [] if p not in remove and _names(current(p) or "", path)
        ]
        if named:
            kept[path] = f"named in {', '.join(named)}"
            continue
        remove[path] = ("the generated file", None)

    for e in rule["lines"]:
        path, data = e["path"], found.get(e["path"])
        if data is None:
            continue
        if isinstance(data, str):
            kept[path] = data
            continue
        text = current(path)
        if text is None:
            kept[path] = "not text"
            continue
        lines = text.splitlines(keepends=True)
        gone = [ln for ln in lines if e["line"].fullmatch(ln.rstrip("\r\n"))]
        if not gone:
            continue
        if e.get("with") and found.get(e["with"]) is not None and e["with"] not in remove:
            kept[path] = f"{e['with']} stays"
            continue
        new = "".join(ln for ln in lines if ln not in gone)
        edit[path] = (new, (edit.get(path, (None, []))[1]) + gone)
        empty_goes(path, e, new)

    for path in remove:
        edit.pop(path, None)
    return {"remove": remove, "edit": edit, "kept": kept}


def look(home, path, uid):
    """(stat, bytes) of HOME/PATH, as the person reads it; (None, None) where nothing is;
    (stat or None, why) where it is not looked into."""
    full = os.path.join(home, path)
    try:
        st = os.lstat(full)
    except FileNotFoundError:
        return None, None
    except OSError as e:
        return None, f"cannot be read: {e.strerror}"
    if not stat.S_ISREG(st.st_mode):
        return st, "not a regular file"
    if st.st_uid != uid:
        return st, "not the person's"
    if st.st_nlink > 1:
        return st, "has other hard links"
    if st.st_size > LIMIT:
        return st, "larger than any generated file"
    try:
        fd = os.open(full, READ)
    except OSError as e:
        return st, f"cannot be read: {e.strerror}"
    with os.fdopen(fd, "rb") as f:
        return st, f.read(LIMIT + 1)


def _unchanged(full, st):
    now = os.lstat(full)
    return (now.st_ino, now.st_size, now.st_mtime_ns) == (st.st_ino, st.st_size, st.st_mtime_ns)


def write(full, text, st):
    """FULL replaced by TEXT, with its mode and group, if it is still the file of ST."""
    directory, name = os.path.split(full)
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fchmod(f.fileno(), stat.S_IMODE(st.st_mode))
            if os.fstat(f.fileno()).st_gid != st.st_gid:
                os.fchown(f.fileno(), -1, st.st_gid)
            os.fsync(f.fileno())
        if not _unchanged(full, st):
            raise OSError(0, "changed while it was read", full)
        os.replace(tmp, full)
    except BaseException:
        os.unlink(tmp)
        raise


def person(rules, home, uid, apply):
    """{rule name: {"removed": {path: why}, "edited": {path: how many pieces went},
    "kept": {path: why}, "diff": text, "record": {path: what the record keeps}}} for one
    home, read (and with APPLY changed) by the calling process."""
    out = {}
    for rule in rules:
        stats, found = {}, {}

        def read(path):
            if path not in found:
                stats[path], found[path] = look(home, path, uid)
            return found[path]

        rule = with_includes(rule, home, read)
        for path in rule_paths(rule):
            read(path)
        verdict = judge(rule, found)
        done = {"removed": {}, "edited": {}, "kept": dict(verdict["kept"]), "diff": "", "record": {}}
        diff = []
        for path, (why, gone) in verdict["remove"].items():
            full = os.path.join(home, path)
            try:
                if apply:
                    if not _unchanged(full, stats[path]):
                        raise OSError(0, "changed while it was read", full)
                    os.unlink(full)
                done["removed"][path] = why
                # Of a whole generated file (a key) its digest alone; else what went.
                done["record"][path] = (
                    {"removed": gone} if gone else {"sha256": hashlib.sha256(found[path]).hexdigest()}
                )
                if gone:
                    old = found[path].decode("utf-8").splitlines(True)
                    diff += difflib.unified_diff(old, [], path, f"(removed: {why})", n=0)
                else:
                    diff.append(f"--- {path}\n+++ (removed: {why})\n")
            except OSError as e:
                done["kept"][path] = f"not removed: {e.strerror}"
        for path, (new, gone) in verdict["edit"].items():
            full = os.path.join(home, path)
            try:
                if apply:
                    write(full, new, stats[path])
                done["edited"][path] = len(gone)
                done["record"][path] = {"removed": gone}
                old = found[path].decode("utf-8")
                # Only what goes: the rest of a person's file stays out of the run's output.
                diff += difflib.unified_diff(old.splitlines(True), new.splitlines(True), path, path, n=0)
            except OSError as e:
                done["kept"][path] = f"not edited: {e.strerror}"
        done["diff"] = "".join(diff)
        if any(done[k] for k in ("removed", "edited", "kept")):
            out[rule["name"]] = done
    return out


def as_person(login, uid, gid, work):
    """WORK() run in a child process with the person's UID, GID and groups; its result
    (JSON) back."""
    read, written = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        code = 0
        try:
            if os.geteuid() == 0:
                os.initgroups(login, gid)
                os.setresgid(gid, gid, gid)
                os.setresuid(uid, uid, uid)
            elif os.geteuid() != uid:
                raise PermissionError("only root acts for another person")
            reply = {"ok": work()}
        except BaseException as e:  # reported, never raised in the child
            reply = {"error": f"{type(e).__name__}: {e}"}
            code = 1
        with os.fdopen(written, "w") as f:
            json.dump(reply, f)
        os._exit(code)
    os.close(written)
    with os.fdopen(read) as f:
        reply = f.read()
    os.waitpid(pid, 0)
    return json.loads(reply) if reply else {"error": "the person's process said nothing"}


def append_record(path, entries):
    """ENTRIES appended to PATH (JSON lines), root's alone."""
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        for entry in entries:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def run(rules, people, record, apply):
    """The module's result for PEOPLE ({login: home}) under RULES."""
    result = {"people": {}, "counts": {}, "unread": {}, "changed": False}
    steps = []
    counts = result["counts"]
    when = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    entries = []
    for login, home in sorted(people.items()):
        try:
            account = pwd.getpwnam(login)
        except KeyError:
            result["unread"][login] = "no account"
            continue
        try:
            home_st = os.stat(home)
        except OSError:
            result["unread"][login] = "no home"
            continue
        if not stat.S_ISDIR(home_st.st_mode) or home_st.st_uid != account.pw_uid:
            result["unread"][login] = "the home is not the person's directory"
            continue
        reply = as_person(login, account.pw_uid, account.pw_gid,
                          lambda: person(rules, home, account.pw_uid, apply))  # fmt: skip
        if "error" in reply:
            result["unread"][login] = reply["error"]
            continue
        for name, done in reply["ok"].items():
            for what in ("removed", "edited", "kept"):
                for path, why in done[what].items():
                    key = f"{name}: {what} {path}" + (f" ({why})" if what == "kept" else "")
                    counts[key] = counts.get(key, 0) + 1
                    if what != "kept":
                        result["changed"] = True
                        entries.append({"time": when, "login": login, "rule": name, "path": path,
                                        "action": what, **done["record"][path]})  # fmt: skip
            if done["diff"]:
                steps += [f"# {login}, {name}", *done["diff"].splitlines()]
            done.pop("diff")
            done.pop("record")
        if reply["ok"]:
            result["people"][login] = reply["ok"]
    if apply and entries:
        append_record(record, entries)
    # What goes, per person: the lines and blocks, and a whole file by its name alone.
    result["diff"] = deepops_diff.actions(steps)
    return result


def main():
    module = AnsibleModule(
        argument_spec={
            "rules": {"type": "list", "elements": "dict", "required": True},
            "people": {"type": "dict", "required": True},
            "record": {"type": "path", "required": True},
        },
        supports_check_mode=True,
    )
    try:
        rules = check_rules(module.params["rules"])
    except (RuleError, re.error) as e:
        module.fail_json(msg=f"home_leftovers rules: {e}")
    result = run(rules, module.params["people"], module.params["record"], not module.check_mode)
    module.exit_json(**result)


if __name__ == "__main__":
    main()
