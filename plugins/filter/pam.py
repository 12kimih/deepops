"""PAM profiles: Debian's as pam-auth-update records them, and the RHEL family's
authselect profile deepops composes from the same profile files.

    {{ debconf_show_output | pam_profiles_recorded }}         ["unix", "systemd", ...]
    {{ profile_text | pam_profile_held(stacks) }}             whether STACKS have its lines
    {{ base_files | authselect_profile(profiles, takes) }}    {file: template text}
    {{ 'deepops-break-glass' | authselect_feature }}          with-deepops-break-glass
    {{ 'systemd' | authselect_feature('session pam_systemd.so') }}  without-session-pam_systemd
    {{ composed | authselect_deepops_features(profile_names, takes) }}  the ones it names

pam-auth-update writes every /etc/pam.d/common-* file from the profiles it records in
debconf (libpam-runtime/profiles), not from the files: a profile off in a file but on in
the record comes back at its next run. roles/pam_profile reads both.

On the RHEL family authselect writes the PAM stacks, from the profile selected, and a
local change is a custom profile (authselect-profiles(5)). deepops' (custom/deepops) is
its base profile's templates with two kinds of line, each behind a feature authselect
switches (authselect enable-feature): a deepops profile's lines, in pam-auth-update's
profile format, behind with-<profile>; and each base line deepops may take out (a
stack and a module, roles/pam_profile vars), behind without-<stack>-<module>.
"""

import re

KEY = "libpam-runtime/profiles:"
STACKS = ("auth", "account", "password", "session")
# A PAM line: type (a leading - hides a missing module), control (a word or [..]), the rest.
LINE = re.compile(r"^(-?)(auth|account|password|session)\s+(\[[^\]]*\]|\S+)\s+(\S+)(.*)$")


def pam_profiles_recorded(text):
    """The profiles in TEXT (`debconf-show libpam-runtime`'s output; a seen question is
    marked "* "), [] when it records none."""
    for line in (text or "").splitlines():
        line = line.strip().lstrip("*").strip()
        if line.startswith(KEY):
            return [p.strip() for p in line[len(KEY) :].split(",") if p.strip()]
    return []


def pam_profile_held(profile, stacks):
    """Whether each line of PROFILE (a profile's text in pam-auth-update's format) is in
    STACKS ({stack: its common-* file's text}) as the profile has it now: pam-auth-update
    writes a profile's lines when it runs, so a changed profile is not the host's until it
    runs again. True for no profile, and for one with a Primary stack (the distribution's
    own, whose lines are written with the jumps of the stack they land in)."""
    try:
        wanted = parse_profile(profile)
    except ValueError:
        return True
    held = {
        stack: {
            (m.group(3), " ".join((m.group(4) + m.group(5)).split()))
            for m in map(LINE.match, (text or "").splitlines())
            if m
        }
        for stack, text in (stacks or {}).items()
    }
    return all(
        (control, " ".join(rest.split())) in held.get(stack, ())
        for stack, lines in wanted.items()
        for control, rest in lines
    )


def _module(name):
    return name.rsplit("/", 1)[-1].removesuffix(".so")


def authselect_feature(name, take=""):
    """The authselect feature of profile NAME: with-NAME for a deepops profile, and for a
    base line it takes out (TAKE, "<stack> <module>") without-<stack>-<module>."""
    if not take:
        return f"with-{name}"
    stack, module = take.split()
    return f"without-{stack}-{_module(module)}"


def parse_profile(text):
    """{stack: [(control, module and arguments)]} of a profile in pam-auth-update's
    format (Name:, then per stack <Stack>-Type: and <Stack>: with indented lines). Only
    Additional lines: a Primary profile replaces the base's own, which deepops never
    does. Session-Interactive-Only has no counterpart: authselect's stacks are all
    interactive (system-auth, password-auth)."""
    fields, lines, current = {}, {}, None
    for raw in (text or "").splitlines():
        if raw[:1] in (" ", "\t") and current:
            if raw.strip():
                lines.setdefault(current, []).append(raw.strip())
            continue
        current = None
        if ":" in raw:
            key, value = raw.split(":", 1)
            key = key.strip().lower()
            fields[key] = value.strip()
            if key in STACKS:
                current = key
    out = {}
    for stack, body in lines.items():
        kind = fields.get(f"{stack}-type", "Additional")
        if kind != "Additional":
            raise ValueError(f"{stack.title()}-Type {kind}: only Additional lines are composed")
        for line in body:
            match = re.match(r"^(\[[^\]]*\]|\S+)\s+(.+)$", line)
            if not match:
                raise ValueError(f"not a PAM line: {line!r}")
            out.setdefault(stack, []).append((match.group(1), match.group(2)))
    return out


def authselect_profile(base, profiles, takes=()):
    """{file: template} of custom/deepops: BASE ({file: its base profile's template})
    with each line of TAKES ("<stack> <module>") behind {exclude if "without-..."}, and
    each profile of PROFILES ({name: text}) added, its lines last in their stack, behind
    {include if "with-<name>"}. Every feature off, the base's stacks are as they were."""
    parsed = []
    for take in takes or ():
        parts = take.split()
        if len(parts) != 2 or parts[0] not in STACKS:
            raise ValueError(f"a line to take out is '<stack> <module>', not {take!r}")
        parsed.append(parts)
    added = {name: parse_profile(text) for name, text in sorted((profiles or {}).items())}
    out = {}
    for name, text in sorted(base.items()):
        lines = (text or "").splitlines()
        last = {}
        for i, line in enumerate(lines):
            match = LINE.match(line)
            if not match:
                continue
            stack, module = match.group(2), match.group(4)
            last[stack] = i
            for take_stack, take_module in parsed:
                if stack == take_stack and _module(module) == _module(take_module):
                    feature = authselect_feature("", f"{stack} {module}")
                    lines[i] = f'{line} {{exclude if "{feature}"}}'
        inserts = {}
        for profile, stacks in added.items():
            for stack, body in stacks.items():
                if stack not in last:
                    raise ValueError(f"{name} has no {stack} stack for profile {profile}")
                for control, rest in body:
                    feature = authselect_feature(profile)
                    inserts.setdefault(last[stack], []).append(
                        f'{stack:<12}{control:<45}{rest} {{include if "{feature}"}}'
                    )
        composed = []
        for i, line in enumerate(lines):
            composed.append(line)
            composed.extend(inserts.get(i, []))
        out[name] = "\n".join(composed) + "\n"
    return out


def authselect_deepops_features(composed, profiles, takes=()):
    """The features of deepops' PROFILES (names) and TAKES that the COMPOSED files
    ({file: template}, authselect_profile) name: a line to take out the base lacks has
    none, and authselect refuses a feature its profile does not name."""
    text = "\n".join(composed.values())
    wanted = [authselect_feature(name) for name in profiles]
    wanted += [authselect_feature("", take) for take in takes]
    return [feature for feature in wanted if f'"{feature}"' in text]


class FilterModule:
    def filters(self):
        return {
            "pam_profiles_recorded": pam_profiles_recorded,
            "pam_profile_held": pam_profile_held,
            "authselect_feature": authselect_feature,
            "authselect_profile": authselect_profile,
            "authselect_deepops_features": authselect_deepops_features,
        }
