"""What a change of sshd's configuration does to how it lets people in (roles/sshd).

before | sshd_auth_lost(after)  -> one line per authentication setting AFTER weakens or
                                   drops against BEFORE, both `sshd -T` output (lines
                                   "<key> <value>", keys in lower case); [] when none

Weakened: a setting that lets more in (PasswordAuthentication, KbdInteractive- and
ChallengeResponseAuthentication, PermitEmptyPasswords from no to yes; PermitRootLogin
towards yes). Dropped: any change of a setting the way in rests on, whichever way: PAM
(UsePAM: the account and session phases, RHEL's 50-redhat.conf turns it on), the keys
and who may log in (PubkeyAuthentication, AuthorizedKeysFile and -Command,
AuthenticationMethods, TrustedUserCAKeys, Allow/Deny Users/Groups), and the algorithms
a system crypto policy sets (RHEL's include in 50-redhat.conf): Ciphers, MACs,
KexAlgorithms, HostKeyAlgorithms, PubkeyAcceptedAlgorithms, CASignatureAlgorithms,
GSSAPIKexAlgorithms, RequiredRSASize.

Standard library only.
"""

YES_NO = ("passwordauthentication", "kbdinteractiveauthentication", "challengeresponseauthentication",
          "permitemptypasswords")  # fmt: skip
ROOT_LOGIN = {"no": 0, "forced-commands-only": 1, "prohibit-password": 2, "without-password": 2, "yes": 3}
KEPT = ("usepam", "pubkeyauthentication", "authorizedkeysfile", "authorizedkeyscommand",
        "authorizedkeyscommanduser", "authorizedprincipalsfile", "authenticationmethods", "trustedusercakeys",
        "allowusers", "allowgroups", "denyusers", "denygroups", "ciphers", "macs", "kexalgorithms",
        "hostkeyalgorithms", "pubkeyacceptedalgorithms", "pubkeyacceptedkeytypes", "casignaturealgorithms",
        "gssapikexalgorithms", "requiredrsasize")  # fmt: skip


def _settings(lines):
    found = {}
    for line in lines or []:
        key, _, value = str(line).strip().partition(" ")
        if key:
            found.setdefault(key.lower(), []).append(value.strip())
    return {key: " ".join(values) for key, values in found.items()}


def sshd_auth_lost(before, after):
    old, new = _settings(before), _settings(after)
    lost = []
    for key in YES_NO:
        if old.get(key) == "no" and new.get(key) == "yes":
            lost.append(f"{key} no -> yes")
    a, b = old.get("permitrootlogin"), new.get("permitrootlogin")
    if a in ROOT_LOGIN and b in ROOT_LOGIN and ROOT_LOGIN[b] > ROOT_LOGIN[a]:
        lost.append(f"permitrootlogin {a} -> {b}")
    for key in KEPT:
        if old.get(key) != new.get(key):
            lost.append(f"{key} {old.get(key, '(unset)')} -> {new.get(key, '(unset)')}")
    return lost


class FilterModule:
    def filters(self):
        return {"sshd_auth_lost": sshd_auth_lost}
