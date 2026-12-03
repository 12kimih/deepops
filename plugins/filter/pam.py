"""Debian's PAM profiles as pam-auth-update records them.

    {{ debconf_show_output | pam_profiles_recorded }}  ["unix", "systemd", ...]

pam-auth-update writes every /etc/pam.d/common-* file from the profiles it records in
debconf (libpam-runtime/profiles), not from the files: a profile off in a file but on in
the record comes back at its next run. roles/pam_profile reads both.
"""

KEY = "libpam-runtime/profiles:"


def pam_profiles_recorded(text):
    """The profiles in TEXT (`debconf-show libpam-runtime`'s output; a seen question is
    marked "* "), [] when it records none."""
    for line in (text or "").splitlines():
        line = line.strip().lstrip("*").strip()
        if line.startswith(KEY):
            return [p.strip() for p in line[len(KEY) :].split(",") if p.strip()]
    return []


class FilterModule:
    def filters(self):
        return {"pam_profiles_recorded": pam_profiles_recorded}
