"""The names host-based trust lists each member by (roles/sshd), the lines of SSH trust
files that name given hosts, to keep a peer's lines as they are when it cannot be read in
a run (roles/peer_read: peer_read_unread), and root's break-glass lines
(roles/root_access).

text | ssh_lines_naming(names, but)     -> the lines whose first field (comma-separated
                                           names, known_hosts(5) and shosts.equiv) holds
                                           one of NAMES that is not one of BUT, comments
                                           and blanks aside: a name a written member has
                                           too (an alias, an address resolved to
                                           localhost) would keep that member's lines
                                           beside the ones written anew, once more a run
text | authorized_keys_from(addresses, but)
                                        -> the authorized_keys lines whose from= option
                                           (sshd(8) AUTHORIZED_KEYS FILE FORMAT) is one of
                                           ADDRESSES that is not one of BUT (as
                                           ssh_lines_naming's)
addresses | hostbased_names(facts, resolved)
                                        -> {host: every name it is reached by}: its
                                           inventory name, the hostname and fqdn of its
                                           FACTS ({host: facts}), each of its ADDRESSES
                                           ({host: [address]}) and the names RESOLVED
                                           (getent hosts lines: address name alias...)
                                           gives those addresses; in that order, once each
hostvars | root_access_sources(hosts)   -> {host: the address it connects from}: its
                                           root_access_source, else its ansible_host
output | root_access_key_lines(sources) -> one from="<source>" line per public key in
                                           OUTPUT ({host: its *.pub files' text})

Standard library only.
"""

import re

FROM = re.compile(r'(?:^|,)from="([^"]*)"')


def _lines(text):
    return [line for line in (text or "").splitlines() if line.strip() and not line.lstrip().startswith("#")]


def ssh_lines_naming(text, names, but=()):
    wanted = {str(n) for n in names or [] if str(n)} - {str(n) for n in but or []}
    return [line for line in _lines(text) if wanted & set(line.split()[0].split(","))]


def authorized_keys_from(text, addresses, but=()):
    wanted = {str(a) for a in addresses or [] if str(a)} - {str(a) for a in but or []}
    out = []
    for line in _lines(text):
        match = FROM.search(line.split()[0])
        if match and match.group(1) in wanted:
            out.append(line)
    return out


def hostbased_names(addresses, facts=None, resolved=None):
    by_address = {}
    for line in resolved or []:
        fields = str(line).split()
        if len(fields) > 1:
            by_address.setdefault(fields[0], fields[1:])
    out = {}
    for host, listed in (addresses or {}).items():
        own = (facts or {}).get(host) or {}
        own = own if hasattr(own, "get") else {}
        names = [host, own.get("hostname"), own.get("fqdn"), *listed]
        names += [name for address in listed for name in by_address.get(str(address), [])]
        out[host] = list(dict.fromkeys(str(n) for n in names if n))
    return out


def root_access_sources(hostvars, hosts):
    return {
        host: str(hostvars[host].get("root_access_source") or hostvars[host].get("ansible_host") or host)
        for host in hosts or []
    }


def root_access_key_lines(output, sources):
    return [
        f'from="{sources[host]}" {key.strip()}'
        for host in sources
        for key in str((output or {}).get(host, "")).splitlines()
        if key.strip()
    ]


class FilterModule:
    def filters(self):
        return {
            "ssh_lines_naming": ssh_lines_naming,
            "authorized_keys_from": authorized_keys_from,
            "hostbased_names": hostbased_names,
            "root_access_sources": root_access_sources,
            "root_access_key_lines": root_access_key_lines,
        }
