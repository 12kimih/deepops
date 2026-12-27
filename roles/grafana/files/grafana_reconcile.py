#!/usr/bin/env python3
"""Converge Grafana's dashboard state on what provisioning declares.

File provisioning leaves state behind that it never repairs:
  - a provisioned dashboard stays in its folder when the provider's folder changes
    (Grafana re-reads a file only when its checksum changes);
  - a folder keeps its title when the provider's folder title changes;
  - a dashboard whose file went away while deletion was disabled becomes an ordinary,
    unprovisioned dashboard that provisioning never removes.
This makes each managed folder (--folders) that holds a shipped dashboard exist under its
fixed UID with its title, deletes retired dashboards (by UID, only unprovisioned ones),
re-homes provisioned dashboards that sit in another folder than their file's (the file is
moved aside, provisioning reloaded, the file restored and provisioning reloaded again: the
supported way, as Grafana refuses to delete or move a provisioned dashboard), and removes,
once empty, the folders those left, retired folders (--retire-folders), managed folders
nothing fills, and duplicates of a managed folder's title.
With --people it deletes the users of everyone else a sign-in made, which ends their sessions.

Run as root on the Grafana host (it moves provisioned files). Prints JSON
{"changed": bool, "actions": [...]}; --check only reports. Standard library only.
"""

import argparse
import base64
import configparser
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


class Grafana:
    def __init__(self, url, user, password):
        self.url = url.rstrip("/")
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    def call(self, method, path, body=None, ok=(200,)):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Authorization", self.auth)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            with e:  # the error is the response: closed once read
                status, raw = e.code, e.read()
        if status not in ok:
            raise RuntimeError(f"{method} {path}: HTTP {status}: {raw[:200].decode(errors='replace')}")
        try:
            return status, (json.loads(raw) if raw.strip() else None)
        except ValueError as e:  # a proxy's error page, a Grafana still starting
            raise RuntimeError(f"{method} {path}: not JSON: {raw[:200].decode(errors='replace')}") from e

    def get(self, path, ok=(200,)):
        return self.call("GET", path, ok=ok)

    def reload(self):
        self.call("POST", "/api/admin/provisioning/dashboards/reload")

    def dashboards(self):
        _, found = self.get("/api/search?type=dash-db&limit=5000")
        return found

    def signed_in(self):
        """The users a sign-in made (the directory, Slack), not Grafana's own."""
        found, page = [], 1
        while True:
            _, some = self.get(f"/api/users?perpage=1000&page={page}")
            found += [u for u in some if u.get("authLabels")]
            if len(some) < 1000:
                return found
            page += 1

    def meta(self, uid):
        status, body = self.get(f"/api/dashboards/uid/{urllib.parse.quote(uid)}", ok=(200, 404))
        return body["meta"] if status == 200 else None


def drop_users(api, people, check):
    """Delete the users who are no longer PEOPLE: Grafana asks who a person is only when they
    sign in, so someone who left would stay signed in until their session ends. One whose
    email is not their login goes too, made by a sign-in of before: the one with Slack finds
    a user by it (grafana.ini), and the next sign-in makes them anew."""
    actions = []
    for user in api.signed_in():
        if user["login"] not in people:
            why = "not in the roster"
        elif user.get("email") != user["login"]:
            why = "made by an earlier sign-in"
        else:
            continue
        actions.append(f"delete user {user['login']}: {why}")
        if not check:
            api.call("DELETE", f"/api/admin/users/{user['id']}")
    return actions


def unread(error):
    """os.walk's onerror: it leaves out a directory it cannot read in silence, and a folder
    without files counts as one to remove. One that is not there has none."""
    if not isinstance(error, FileNotFoundError):
        raise error


def shipped(dashboards_path, folders):
    """{uid: (folder, file)} of every dashboard file under a folder's directory."""
    found = {}
    for folder in folders:
        for top, dirs, names in os.walk(os.path.join(dashboards_path, folder), onerror=unread):
            dirs.sort()
            for name in sorted(n for n in names if n.endswith(".json")):
                path = os.path.join(top, name)
                with open(path, encoding="utf-8") as f:
                    uid = json.load(f).get("uid")
                if uid in found:
                    raise RuntimeError(f"{uid}: in {found[uid][1]} and {path}")
                if uid:
                    found[uid] = (folder, path)
    return found


def reconcile(api, folders, dashboards_path, retired, retired_folders, check):
    actions = []

    def act(text, fn=None):
        actions.append(text)
        if fn and not check:
            fn()

    files = shipped(dashboards_path, folders)
    used = {folder for folder, _ in files.values()}
    former = set(retired_folders)
    for uid, title in folders.items():
        status, folder = api.get(f"/api/folders/{urllib.parse.quote(uid)}", ok=(200, 404))
        if uid not in used:
            if status == 200:
                former.add(uid)  # a folder no component fills here (Slurm without Slurm)
        elif status == 404:
            act(
                f"create folder {title!r} ({uid})",
                lambda uid=uid, title=title: api.call("POST", "/api/folders", {"uid": uid, "title": title}),
            )
        elif folder["title"] != title:
            act(
                f"rename folder {folder['title']!r} to {title!r} ({uid})",
                lambda uid=uid, title=title: api.call(
                    "PUT", f"/api/folders/{uid}", {"title": title, "overwrite": True}
                ),
            )

    for uid in retired:
        meta = api.meta(uid)
        if meta is None:
            continue
        if meta.get("provisioned"):
            actions.append(
                f"keep retired dashboard {uid}: still provisioned by {meta.get('provisionedExternalId')}"
            )
            continue
        former.add(meta.get("folderUid") or "")
        act(
            f"delete retired dashboard {uid} ({meta.get('folderTitle')})",
            lambda uid=uid: api.call("DELETE", f"/api/dashboards/uid/{uid}"),
        )

    moves = []
    for dash in api.dashboards():
        meta = api.meta(dash["uid"])
        if not meta or not meta.get("provisioned") or dash["uid"] not in files:
            continue
        folder, path = files[dash["uid"]]
        if meta.get("folderUid") == folder:
            continue
        former.add(meta.get("folderUid") or "")
        moves.append(path)
        actions.append(
            f"move dashboard {dash['uid']} from {meta.get('folderTitle')!r} to {folders[folder]!r}"
        )
    if moves and not check:
        aside = [(p, p + ".reconcile") for p in moves]
        for src, dst in aside:
            os.rename(src, dst)
        try:
            api.reload()  # Grafana deletes the dashboards whose files are gone
        finally:
            for src, dst in aside:
                os.rename(dst, src)
        api.reload()  # and provisions them again, in their folders

    # Folders under a managed title but another UID are earlier homes too: a provider
    # created them before the folder had a fixed UID.
    for uid in used:
        title = folders[uid]
        _, same = api.get(f"/api/search?type=dash-folder&query={urllib.parse.quote(title)}&limit=5000")
        former.update(f["uid"] for f in same if f.get("title") == title)
    former.discard("")  # the root ("General") is not a folder
    former -= used
    for uid in sorted(former):
        status, folder = api.get(f"/api/folders/{urllib.parse.quote(uid)}", ok=(200, 404))
        if status == 404:
            continue
        _, left = api.get(f"/api/search?folderUIDs={urllib.parse.quote(uid)}&limit=1")
        if check:
            actions.append(f"delete folder {folder['title']!r} ({uid}) once emptied")
        elif not left:
            act(
                f"delete emptied folder {folder['title']!r} ({uid})",
                lambda uid=uid: api.call("DELETE", f"/api/folders/{uid}"),
            )
    return actions


def admin_of(path, user):
    """The admin user (USER where it names none) and password of the grafana.ini at PATH.
    Three double quotes around a value are the file's, not the value's: Grafana asks for
    them where a password has a # or ;."""
    ini = configparser.ConfigParser(interpolation=None)
    if not ini.read(path):
        raise OSError(f"{path} cannot be read")
    password = ini.get("security", "admin_password")
    if len(password) >= 6 and password.startswith('"""') and password.endswith('"""'):
        password = password[3:-3]
    return ini.get("security", "admin_user", fallback=user), password


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", required=True)
    p.add_argument("--folders", required=True, type=json.loads, help='JSON {"UID": "title"}')
    p.add_argument("--dashboards-path", required=True)
    p.add_argument("--retire", nargs="*", default=[], metavar="UID")
    p.add_argument("--retire-folders", nargs="*", default=[], metavar="UID")
    p.add_argument(
        "--people", nargs="+", metavar="LOGIN", help="who may be signed in (nobody is dropped without)"
    )
    p.add_argument("--ini", help="grafana.ini holding the admin user and password")
    p.add_argument("--password-stdin", action="store_true", help="read the admin password from stdin")
    p.add_argument("--user", default="admin")
    p.add_argument("--check", action="store_true")
    args = p.parse_args(argv)

    user = args.user
    if not args.password_stdin and not args.ini:
        p.error("one of --ini or --password-stdin is required")
    try:
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            user, password = admin_of(args.ini, user)
        api = Grafana(args.url, user, password)
        actions = reconcile(
            api,
            args.folders,
            args.dashboards_path,
            args.retire,
            args.retire_folders,
            args.check,
        )
        if args.people:
            actions += drop_users(api, set(args.people), args.check)
    except (OSError, configparser.Error) as e:  # no configuration, or no Grafana answering
        if args.check:
            # A first install's preview: nothing written, nothing started yet. The run
            # that starts Grafana reconciles. A Grafana that answers wrongly still fails.
            print(json.dumps({"changed": False, "actions": [f"not reconciled yet ({e}): the run will"]}))
            return 0
        print(f"grafana_reconcile: {e}", file=sys.stderr)
        return 1
    except RuntimeError as e:  # Grafana answered, but not as it should (401, not JSON)
        print(f"grafana_reconcile: {e}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {"changed": bool(actions) and not all(a.startswith("keep ") for a in actions), "actions": actions}
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
