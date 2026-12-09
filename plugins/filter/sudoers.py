"""sudoers drop-ins and what sudo grants a login (roles/cluster_sudoers,
playbooks/bootstrap/bootstrap-sudo.yml).

login | sudoers_dropin_name             -> the /etc/sudoers.d name bootstrap-sudo.yml gives
                                           LOGIN's grant: the login, each character but
                                           A-Z a-z 0-9 _ - made "_" (sudo skips a name
                                           with a dot or ending in "~", sudoers(5))
listing | sudoers_other_grant(rules)    -> whether `sudo -l -U <login>` (LISTING, LC_ALL=C)
                                           shows a grant beyond the user specifications
                                           of RULES (a drop-in's text)

A grant is a line of the listing's "may run the following commands" part; a user
specification of RULES is a line that is not blank, a comment, an include, a Defaults or
an alias (continuations joined). Counting cannot tell which file a line came from, so
the caller proves become still works after removing RULES (roles/way_back) and puts
them back otherwise.

Standard library only.
"""

import re

KEEP = re.compile(r"[^A-Za-z0-9_-]")
NOT_A_SPEC = re.compile(r"^(Defaults|User_Alias|Runas_Alias|Host_Alias|Cmnd_Alias|Cmd_Alias)\b|^[#@]")


def sudoers_dropin_name(login):
    return KEEP.sub("_", str(login))


def _specs(rules):
    joined = re.sub(r"\\\n", " ", str(rules or ""))
    return [
        line.strip() for line in joined.splitlines() if line.strip() and not NOT_A_SPEC.match(line.strip())
    ]


def _grants(listing):
    lines = str(listing or "").splitlines()
    start = next((i for i, line in enumerate(lines) if "may run the following commands" in line), None)
    if start is None:
        return []
    out = []
    for line in lines[start + 1 :]:
        if not line.strip():
            break
        if line[:1].isspace():
            out.append(line.strip())
    return out


def sudoers_other_grant(listing, rules):
    return len(_grants(listing)) > len(_specs(rules))


class FilterModule:
    def filters(self):
        return {"sudoers_dropin_name": sudoers_dropin_name, "sudoers_other_grant": sudoers_other_grant}
