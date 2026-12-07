"""What a read of other hosts brought back (roles/peer_read).

results | peer_read_got   -> {peer: its facts, or its command's stdout} for each item of a
                             looped setup or command that was read: reached, and facts
                             returned or exit status 0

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
        if result.get("ansible_facts"):
            got[result["item"]] = _named(result["ansible_facts"])
        elif result.get("rc") == 0:
            got[result["item"]] = result.get("stdout", "")
    return got


class FilterModule:
    def filters(self):
        return {"peer_read_got": peer_read_got}
