#!/usr/bin/python
"""The Grafana organisation of the log search: its administrators, data source, dashboard."""

DOCUMENTATION = r"""
module: grafana_logs_org
short_description: Keep the organisation only administrators search the logs in
description:
  - In open-source Grafana any member of an organisation may send any query to each of its
    data sources, whatever dashboards they may open (data source permissions are Grafana
    Enterprise's), so a data source for administrators alone is in an organisation whose
    members are the administrators alone.
  - Through Grafana's HTTP API, not provisioning files, which name an organisation by a
    number the database gives it, and keep Grafana from starting where it has none of
    that number (a new database).
  - Supports check mode. Standard library only.
options:
  url: {description: Where Grafana answers, type: str, required: true}
  user: {description: Grafana's own administrator, type: str, required: true}
  password: {description: Its password, type: str, required: true}
  org: {description: The organisation's name, type: str, required: true}
  state:
    description:
      - C(present) keeps it as given, C(query) only returns its number, C(absent) takes
        the data source and the dashboard out. The organisation and what people made in
        it stay.
    type: str
    choices: [present, absent, query]
    default: present
  members:
    description: The logins that may be in it; every other member but I(user) is removed.
    type: list
    elements: str
    default: []
  role: {description: Their role there, type: str, default: Editor}
  datasource:
    description: The data source as Grafana's API takes it, with its uid.
    type: dict
    default: {}
  datasource_password: {description: Its basic authentication password, type: str, default: ""}
  dashboard:
    description: The dashboard's model, with its uid.
    type: dict
    default: {}
"""

import base64
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request

from ansible.module_utils import deepops_diff
from ansible.module_utils.basic import AnsibleModule

TIMEOUT = 30


class Refused(Exception):
    """Grafana answered, but not as it should."""


class Api:
    def __init__(self, url, user, password):
        self.url = url.rstrip("/")
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self.org = None

    def call(self, method, path, body=None, ok=(200,)):
        """(status, the JSON answered). In the organisation self.org, once it is known."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.url + path, data=data, method=method)
        request.add_header("Authorization", self.auth)
        if self.org:
            request.add_header("X-Grafana-Org-Id", str(self.org))
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
                status, text = answer.status, answer.read()
        except urllib.error.HTTPError as e:
            with e:
                status, text = e.code, e.read()
        if status not in ok:
            raise Refused(f"{method} {path}: HTTP {status}: {text.decode(errors='replace')[:300]}")
        try:
            return status, json.loads(text or b"null")
        except ValueError:
            raise Refused(f"{method} {path}: not JSON") from None


def quoted(text):
    return urllib.parse.quote(text, safe="")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


class Org:
    def __init__(self, api, params, check):
        self.api, self.p, self.check, self.actions, self.removed, self.made = (
            api,
            params,
            check,
            [],
            [],
            False,
        )

    def act(self, text, *call):
        self.actions.append(text)
        return None if self.check else self.api.call(*call)

    def find(self):
        status, org = self.api.call("GET", f"/api/orgs/name/{quoted(self.p['org'])}", ok=(200, 404))
        return org["id"] if status == 200 else 0

    def members(self):
        wanted, mine = set(self.p["members"]), self.p["user"]
        base = f"/api/orgs/{self.api.org}/users"
        here = {u["login"]: u for u in self.api.call("GET", base)[1] if u["login"] != mine}
        for login, user in sorted(here.items()):
            # Someone of another role too, to be added again: Grafana refuses to change the
            # role of a person a sign-in made.
            if login not in wanted or user["role"] != self.p["role"]:
                self.act(f"remove {login}", "DELETE", f"{base}/{user['userId']}")
                self.removed.append(login)
                del here[login]
        for login in sorted(wanted - set(here)):
            # Whoever has never signed in joins at the sign-in (ldap.toml, grafana.ini).
            status, _ = self.api.call("GET", f"/api/users/lookup?loginOrEmail={quoted(login)}", ok=(200, 404))
            if status == 200:
                self.act(f"add {login}", "POST", base, {"loginOrEmail": login, "role": self.p["role"]})

    def datasource(self):
        """The password cannot be read back: a digest of it beside the settings says
        whether it is the one given."""
        want = {**self.p["datasource"], "jsonData": {
            **self.p["datasource"].get("jsonData", {}), "deepopsPasswordDigest": digest(self.p["datasource_password"])}}  # fmt: skip
        path = f"/api/datasources/uid/{quoted(want['uid'])}"
        status, have = self.api.call("GET", path, ok=(200, 404))
        body = {**want, "secureJsonData": {"basicAuthPassword": self.p["datasource_password"]}}
        if status == 404:
            self.act("add the data source", "POST", "/api/datasources", body)
        elif any(have.get(key) != value for key, value in want.items()):
            self.act("correct the data source", "PUT", path, body)
        for other in self.api.call("GET", "/api/datasources")[1]:
            if other["uid"] != want["uid"] and other["url"] == want["url"]:
                self.act(
                    f"remove the data source {other['name']}",
                    "DELETE",
                    f"/api/datasources/uid/{quoted(other['uid'])}",
                )

    def dashboard(self):
        want = self.p["dashboard"]
        status, found = self.api.call("GET", f"/api/dashboards/uid/{quoted(want['uid'])}", ok=(200, 404))
        # Its id and version are Grafana's own to give.
        if status == 200 and all(found["dashboard"].get(k) == v for k, v in want.items() if k != "id"):
            return
        self.act(
            "save the dashboard",
            "POST",
            "/api/dashboards/db",
            {"dashboard": {**want, "id": None}, "overwrite": True},
        )

    def present(self):
        self.api.org = self.find()
        if not self.api.org:
            made = self.act(
                f"create the organisation {self.p['org']}", "POST", "/api/orgs", {"name": self.p["org"]}
            )
            if made is None:  # check mode: nothing to look into yet
                return 0
            self.api.org, self.made = made[1]["orgId"], True
        self.members()
        self.datasource()
        self.dashboard()
        return self.api.org

    def absent(self):
        self.api.org = self.find()
        if self.api.org:
            for what, path in (("data source", f"/api/datasources/uid/{quoted(self.p['datasource']['uid'])}"),
                               ("dashboard", f"/api/dashboards/uid/{quoted(self.p['dashboard']['uid'])}")):  # fmt: skip
                if self.api.call("GET", path, ok=(200, 404))[0] == 200:
                    self.act(f"remove the {what}", "DELETE", path)
        return self.api.org


def main():
    module = AnsibleModule(
        argument_spec={
            "url": {"type": "str", "required": True},
            "user": {"type": "str", "required": True},
            "password": {"type": "str", "required": True, "no_log": True},
            "org": {"type": "str", "required": True},
            "state": {"type": "str", "choices": ["present", "absent", "query"], "default": "present"},
            "members": {"type": "list", "elements": "str", "default": []},
            "role": {"type": "str", "default": "Editor"},
            "datasource": {"type": "dict", "default": {}},
            "datasource_password": {"type": "str", "default": "", "no_log": True},
            "dashboard": {"type": "dict", "default": {}},
        },
        supports_check_mode=True,
    )
    p = module.params
    org = Org(Api(p["url"], p["user"], p["password"]), p, module.check_mode)
    try:
        number = {"query": org.find, "present": org.present, "absent": org.absent}[p["state"]]()
    except OSError as e:
        # Not running yet (a first install, a preview of one): no organisation to name.
        if p["state"] == "query" or module.check_mode:
            module.exit_json(changed=False, org_id=0, actions=[], msg=f"Grafana does not answer: {e}")
        module.fail_json(msg=f"Grafana does not answer at {p['url']}: {e}")
    except Refused as e:
        # The administrator's password is put right later in the run (roles/grafana).
        if p["state"] == "query":
            module.exit_json(changed=False, org_id=0, actions=[], msg=str(e))
        module.fail_json(msg=str(e), actions=org.actions)
    # As it starts, Grafana looks an organisation up for the sign-in, and forgets what
    # someone removed might do, which it otherwise keeps for a minute.
    restart = bool(org.made or org.removed) and not module.check_mode
    module.exit_json(
        changed=bool(org.actions),
        org_id=number,
        actions=org.actions,
        restart=restart,
        diff=deepops_diff.actions(org.actions),
    )


if __name__ == "__main__":
    main()
