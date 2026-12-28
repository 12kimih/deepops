#!/usr/bin/env python3
"""The secrets in Grafana's database, when the key they are encrypted with changes.

    grafana_secrets.py list DB [--ours UID ...]     what somebody wrote there: JSON, a list
                                                    of {kind, name, org}
    grafana_secrets.py clear DB [--ours UID ...]    starts them afresh, in one transaction

Grafana encrypts them under data keys, and those under [security] secret_key; its pages
name no way from one key to another ("Cannot be changed without requiring an update to data
source settings to re-encode them"), and its cipher checks nothing: under another key they
are read as other bytes, with no error. So they go, and are written again: the role's own
data sources (--ours) by the role, sessions, sign-in tokens and signing keys by Grafana.
`list` names the rest, which only the person who wrote them can write again.

Where they are: pkg/services/secrets/migrator of Grafana 13.4.1 (the tables its own
secrets-migration goes through) and the secret_* tables of [secrets_manager]. A service
account's token is hashed without the key and stays good. Run it on a stopped Grafana."""

import argparse
import hashlib
import json
import sqlite3
import sys

# Without these it is no Grafana database this script knows: nothing is guessed.
NEEDED = {"alert_configuration", "data_keys", "data_source", "plugin_setting", "secrets", "signing_key",
          "user_auth", "user_auth_token"}  # fmt: skip
# Emptied: keys, what only they open, and what Grafana makes again.
EMPTIED = ("data_keys", "signing_key", "secrets", "user_external_session", "user_auth_token", "dashboard_snapshot",
           "alert_configuration_history", "sso_setting", "cloud_migration_session", "cloud_migration_snapshot", "secret_data_key",
           "secret_encrypted_value", "secret_secure_value")  # fmt: skip
TOKENS = ("o_auth_access_token", "o_auth_refresh_token", "o_auth_token_type", "o_auth_id_token")


def holds(text):
    """Whether TEXT, a secure_json_data, holds a secret."""
    return bool(text) and bool(json.loads(text))


def contact_points(config):
    """The contact points in CONFIG, an Alertmanager configuration of Grafana's own, that
    hold a secret, each a mapping of the parsed document."""
    receivers = (config.get("alertmanager_config") or {}).get("receivers") or []
    return [
        c
        for r in receivers
        for c in r.get("grafana_managed_receiver_configs") or []
        if c.get("secureSettings")
    ]


class Database:
    def __init__(self, path, ours):
        self.db = sqlite3.connect(f"file:{path}?mode=rw", uri=True)
        self.ours = set(ours)
        self.tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if missing := sorted(NEEDED - self.tables):
            raise ValueError(
                f"{path} has no table {', '.join(missing)}: not a database of a Grafana this script knows"
            )

    def rows(self, table, query):
        return self.db.execute(query).fetchall() if table in self.tables else []

    def foreign(self):
        found = [("data source", name, org) for org, name, uid, secret in self.rows(
            "data_source", "SELECT org_id, name, uid, secure_json_data FROM data_source")
            if uid not in self.ours and holds(secret)]  # fmt: skip
        found += [("plugin's settings", name, org) for org, name, secret in self.rows(
            "plugin_setting", "SELECT org_id, plugin_id, secure_json_data FROM plugin_setting") if holds(secret)]  # fmt: skip
        for org, text in self.rows("alert_configuration", "SELECT org_id, alertmanager_configuration FROM alert_configuration"):  # fmt: skip
            found += [("contact point", c.get("name", "?"), org) for c in contact_points(json.loads(text))]
        # Beside each data source's secrets there is a copy of them here.
        found += [(f"stored secret of {kind}", name, org) for org, name, kind in self.rows(
            "secrets", "SELECT org_id, namespace, type FROM secrets WHERE type != 'datasource'")]  # fmt: skip
        for table, kind, query in (
            ("sso_setting", "sign-in provider", "SELECT provider, 1 FROM sso_setting"),
            ("dashboard_snapshot", "snapshot", "SELECT name, org_id FROM dashboard_snapshot"),
            ("cloud_migration_session", "cloud migration", "SELECT slug, org_id FROM cloud_migration_session"),
            ("secret_secure_value", "secure value", "SELECT namespace || '/' || name, 1 FROM secret_secure_value"),
            ("resource", "provisioned repository",
             "SELECT name, 1 FROM resource WHERE \"group\" = 'provisioning.grafana.app' AND resource = 'repositories'"),
        ):  # fmt: skip
            found += [(kind, name, org) for name, org in self.rows(table, query)]
        return [
            {"kind": k, "name": n, "org": o}
            for k, n, o in sorted(found, key=lambda f: (f[0], str(f[1]), f[2] or 0))
        ]

    def clear(self):
        with self.db:  # all of it, or none
            for table in EMPTIED:
                if table in self.tables:
                    self.db.execute(f"DELETE FROM {table}")
            self.db.execute("UPDATE user_auth SET " + ", ".join(f"{c} = ''" for c in TOKENS))
            # The role tells its data source's password by a digest beside it: the whole goes.
            self.db.executemany(
                "DELETE FROM data_source WHERE uid = ?", [(uid,) for uid in sorted(self.ours)]
            )
            for table in ("data_source", "plugin_setting"):
                self.db.execute(
                    f"UPDATE {table} SET secure_json_data = '{{}}' WHERE secure_json_data IS NOT NULL"
                )
            for row, text in self.rows("alert_configuration", "SELECT id, alertmanager_configuration FROM alert_configuration"):  # fmt: skip
                config = json.loads(text)
                if points := contact_points(config):
                    for point in points:
                        point["secureSettings"] = {}
                    text = json.dumps(config)
                    self.db.execute(
                        "UPDATE alert_configuration SET alertmanager_configuration = ?, configuration_hash = ? WHERE id = ?",
                        (text, hashlib.md5(text.encode(), usedforsecurity=False).hexdigest(), row),
                    )
        # What was deleted leaves the file too: it was encrypted with a key anybody can read.
        self.db.execute("VACUUM")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("do", choices=["list", "clear"])
    p.add_argument("db")
    p.add_argument("--ours", nargs="*", default=[], help="the UIDs of the role's data sources")
    args = p.parse_args(argv)
    try:
        database = Database(args.db, args.ours)
        if args.do == "list":
            print(json.dumps(database.foreign()))
        else:
            database.clear()
    except (sqlite3.Error, ValueError) as e:
        print(f"grafana_secrets: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
