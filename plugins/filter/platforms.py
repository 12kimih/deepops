"""The operating systems deepops deploys to (deepops_platforms in
roles/platforms/vars/main.yml, docs/deepops/platforms.md): which one a host runs,
and why a play may not run there.

    {{ ansible_facts | platform(deepops_platforms) }}                -> ubuntu-24.04, rocky-9, or ''
    {{ deepops_platforms | platform_refusal(ansible_facts, role) }}  -> '' or why the play stops
    {{ deepops_platforms | platform_pending_roles(ansible_facts) }}   -> the roles pending there

A platform is named by the facts its entry lists, each with the value it must have, so
Ubuntu is matched by its release and Rocky Linux by its major version. `pending` lists
the managed roles not yet ported to a platform, or is `all` while none is; `not_offered`
gives those that never will be, each with why (what they install is not made for it).
Both keep a role from running, so what reads pending roles gets the two together.
`unproven` gives roles that do run there, each with what of its work nobody saw on that
platform: it stops nothing, and the documentation shows it.
"""

DOC = "docs/deepops/platforms.md"


def _facts(facts):
    """FACTS as ansible_facts names them: without the ansible_ prefix the variables have."""
    return {(k[len("ansible_") :] if k.startswith("ansible_") else k): v for k, v in (facts or {}).items()}


def platform(facts, platforms):
    """The key of the platform FACTS (ansible_facts) describe, or '' for none of them."""
    facts = _facts(facts)
    for key, entry in (platforms or {}).items():
        if all(str(facts.get(name, "")) == str(value) for name, value in entry["facts"].items()):
            return key
    return ""


def _held(entry):
    """The roles that do not run on the platform of ENTRY, pending or not offered: a set, or
    'all'."""
    pending = entry.get("pending") or []
    return "all" if pending == "all" else {*pending, *(entry.get("not_offered") or {})}


def platform_pending(platforms, key, roles):
    """The roles of ROLES that do not run on platform KEY, sorted: the one reading of
    `pending` and `not_offered`, for the plays (platform_refusal), the molecule runs and the
    conformance records (scripts/deepops/platforms.py ported)."""
    held = _held(platforms[key])
    return sorted(set(roles)) if held == "all" else sorted(set(roles) & held)


def platform_pending_roles(platforms, facts):
    """The roles not yet ported to the platform FACTS describe, sorted, or 'all'; none
    for a host of no platform (platform_refusal stops every play there)."""
    key = platform(facts, platforms)
    if not key:
        return []
    held = _held(platforms[key])
    return "all" if held == "all" else sorted(held)


def platform_refusal(platforms, facts, role, acts=True):
    """Why ROLE may not run on the host of FACTS; '' when it may. ACTS false: the
    component map gives ROLE nothing to do on this host (kept: roles/deploy_defaults),
    so a role still pending here is no reason to stop the play; an unknown system is."""
    key = platform(facts, platforms)
    if not key:
        f = _facts(facts)
        system = " ".join(str(f[n]) for n in ("distribution", "distribution_version") if f.get(n))
        names = ", ".join(entry["name"] for entry in platforms.values())
        return f"This host runs {system or 'an unknown system'}; deepops deploys to {names} ({DOC})."
    never = (platforms[key].get("not_offered") or {}).get(role)
    if acts and never:
        return f"{role} is not offered on {platforms[key]['name']} ({DOC}): {never}"
    if acts and platform_pending(platforms, key, [role]):
        return (
            f"{role} is not yet ported to {platforms[key]['name']} ({DOC}): the play stops before "
            "it changes the host."
        )
    return ""


def check(platforms, roles):
    """Problems in PLATFORMS, as messages; empty means valid. ROLES: the role names a
    pending list may hold."""
    problems = []
    if not platforms:
        return ["deepops_platforms is empty"]
    for key, entry in platforms.items():
        entry = entry or {}
        for field in ("name", "facts", "image", "pending"):
            if field not in entry:
                problems.append(f"{key}: needs {field}")
        if not isinstance(entry.get("facts"), dict) or not entry.get("facts"):
            problems.append(f"{key}.facts: the ansible_facts that name it, with their values")
        else:
            # A fact is text; YAML reads an unquoted 22.10 as the number 22.1, which no host has.
            problems += [
                f"{key}.facts.{name}: {value!r} is not text: quote it (YAML read it as {type(value).__name__})"
                for name, value in entry["facts"].items()
                if not isinstance(value, str)
            ]
        pending = entry.get("pending")
        if pending != "all":
            if not isinstance(pending, list):
                problems.append(f"{key}.pending: a list of roles, or all")
            else:
                problems += [f"{key}.pending: {r} is no managed role" for r in pending if r not in roles]
                if pending != sorted(set(pending)):
                    problems.append(f"{key}.pending: sorted, each role once")
        for field, needs in (("not_offered", "why"), ("unproven", "what was not seen")):
            listed = entry.get(field) or {}
            if not isinstance(listed, dict):
                problems.append(f"{key}.{field}: each role with {needs}")
                continue
            problems += [f"{key}.{field}: {r} is no managed role" for r in listed if r not in roles]
            problems += [
                f"{key}.{field}.{r}: {needs}, in words"
                for r, words in listed.items()
                if not str(words or "").strip()
            ]
            if isinstance(pending, list):
                problems += [
                    f"{key}: {r} is both pending and {field.replace('_', ' ')}"
                    for r in listed
                    if r in pending
                ]
            if field == "unproven" and isinstance(entry.get("not_offered"), dict):
                problems += [
                    f"{key}: {r} is both not offered and unproven"
                    for r in listed
                    if r in entry["not_offered"]
                ]
    seen = {}
    for key, entry in platforms.items():
        facts = tuple(sorted(((entry or {}).get("facts") or {}).items()))
        if facts in seen:
            problems.append(f"{key}: the same facts as {seen[facts]}")
        seen[facts] = key
    return problems


class FilterModule:
    def filters(self):
        return {
            "platform": platform,
            "platform_pending": platform_pending,
            "platform_refusal": platform_refusal,
            "platform_pending_roles": platform_pending_roles,
        }
