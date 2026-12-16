"""Slack: the administrators' user group's ID, from Slack's own answer, and where an
app's configuration differs from the manifest the deploy writes for it.

    usergroups_response | slack_usergroup_id("@sysadmin")   -> "S0123ABCD", or ""
    manifest | slack_manifest_drift(exported)               -> ["features.slash_commands", ...]

The answer of usergroups.list (its JSON); the handle with or without its @. "" when the
call failed (ok false, missing_scope, no answer) or no group has that handle: the
notices then mention no one (roles/slack_defaults).
"""

import json


def slack_usergroup_id(response, handle):
    """The ID of the user group HANDLE names in RESPONSE (usergroups.list), or ""."""
    want = str(handle or "").lstrip("@")
    if not want or not isinstance(response, dict) or not response.get("ok"):
        return ""
    for group in response.get("usergroups") or []:
        if isinstance(group, dict) and group.get("handle") == want and group.get("id"):
            return str(group["id"])
    return ""


def _empty(value):
    return value is None or value is False or value == "" or value == [] or value == {}


def _same_list(ours, theirs):
    def key(item):
        return json.dumps(item, sort_keys=True)

    return sorted(map(key, ours)) == sorted(map(key, theirs))


def slack_manifest_drift(ours, theirs, path=""):
    """The dotted paths where THEIRS (apps.manifest.export's manifest) differs from OURS.
    A key one side lacks counts as an empty value there (Slack's export states settings
    the deploy's manifest leaves at their default, and adds its _metadata); a list is a
    set (scopes, redirect URLs and commands in any order)."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        out = []
        for key in sorted(set(ours) | set(theirs)):
            if not path and key == "_metadata":
                continue
            where = f"{path}.{key}" if path else key
            if key not in theirs:
                out += [] if _empty(ours[key]) else [where]
            elif key not in ours:
                out += [] if _empty(theirs[key]) else [where]
            else:
                out += slack_manifest_drift(ours[key], theirs[key], where)
        return out
    if isinstance(ours, list) and isinstance(theirs, list):
        return [] if _same_list(ours, theirs) else [path]
    if _empty(ours) and _empty(theirs):
        return []
    return [] if ours == theirs else [path]


class FilterModule:
    def filters(self):
        return {"slack_usergroup_id": slack_usergroup_id, "slack_manifest_drift": slack_manifest_drift}
