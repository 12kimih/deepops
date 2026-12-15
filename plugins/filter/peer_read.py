"""What a read of other hosts brought back (roles/peer_read).

results | peer_read_got   -> {peer: its facts, or its command's stdout} for each item of a
                             looped read_facts or command that was read: reached, and facts
                             returned or exit status 0
peer_read_output | peer_facts(hosts, hostvars[, key])
                          -> {host: its facts} for each of HOSTS: what the read brought
                             back where it read the host, else what this run holds
                             (gathered, or the fact cache's); KEY one fact of them
installed | peer_kept(peer_read_unread)
                          -> {host: its part of the file in place} for each host the read
                             could not reach that the file gives a part

Every role that writes something of other hosts does the same: it reads the hosts it has
no facts of (roles/peer_read), writes each host it knows from its facts, and leaves a host
it could not read as the file in place has it: never dropped, never guessed from facts
it does not have (the Prometheus targets, slurm.conf's TmpDisk, /etc/hosts, the energy
ledger's ratings).

Facts are named as hostvars[peer].ansible_facts names them: without the ansible_ prefix,
ansible_local as it is (ansible-core vars/clean.py, namespace_facts).
"""

PREFIX = "ansible_"


def _named(facts):
    return {
        k[len(PREFIX) :] if k.startswith(PREFIX) and k != "ansible_local" else k: v for k, v in facts.items()
    }


def peer_read_got(results):
    got = {}
    for result in results or []:
        if result.get("unreachable") or result.get("skipped"):
            continue
        if result.get("facts"):
            got[result["item"]] = _named(result["facts"])
        elif result.get("rc") == 0:
            got[result["item"]] = result.get("stdout", "")
    return got


def peer_facts(output, hosts, hostvars, key=""):
    """{host: its facts} for each of HOSTS: OUTPUT's (peer_read_output) where the read
    reached the host, else HOSTVARS' (this run's, or the fact cache's); KEY picks one fact
    of them, {} where a host has none."""
    out = {}
    for host in hosts or ():
        if host in (output or {}):
            facts = output[host] or {}
        else:
            facts = ((hostvars.get(host) or {}).get("ansible_facts") or {}) if host in hostvars else {}
        out[host] = (facts.get(key) or {}) if key else facts
    return out


def peer_kept(installed, unread):
    """{host: what INSTALLED ({host: its part}, read from the file in place) gives it} for
    each host of UNREAD (peer_read_unread) it gives a part: such a host keeps its part as
    it is."""
    return {host: installed[host] for host in unread or () if host in (installed or {})}


class FilterModule:
    def filters(self):
        return {"peer_read_got": peer_read_got, "peer_facts": peer_facts, "peer_kept": peer_kept}
