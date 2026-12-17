"""What cannot change is not copied when Ansible copies data: apply() for this process.

Ansible keeps each YAML file it has read and hands out a deep copy at every further use
(lib/ansible/parsing/dataloader.py, load_from_file): a role's files once for every play
and every role depending on it. Since ansible-core 2.19 each string and number in them
carries tags (the file, line and column it came from), and copy.deepcopy rebuilds every
one of those objects, although both the values (str, int, float, bytes, dates) and the
tags (frozen dataclasses) are immutable. Reading playbooks/slurm-cluster.yml made 22,848
such copies, 316 of 360 profiled seconds; with the immutable ones handed out as they are
it took 24 s instead of 103 (2026-12-17). Dictionaries and lists are still copied, so no
user of a file's data can change another's.

copy.deepcopy does the same for Python's own immutable types; what it asks any other
class for is __deepcopy__, which upstream defines for none of these (ansible-core 2.22.1
and its development branch, 2026-12-17). One upstream defines is left as it is, and
tests/uncopied-constants fails then: this file can go.

plugins/cache/inventory_facts.py applies it: of what ansible.cfg names, the fact cache is
the one thing every command loads before it reads its first playbook (VariableManager's
constructor; a vars plugin comes with the first host, a callback after the playbooks).
"""


def constants():
    """ansible-core's immutable classes a deep copy would rebuild; none before 2.19, which
    has no tags (.venv-kubespray's)."""
    try:
        from ansible.module_utils._internal import _datatag
    except ImportError:
        return []
    values = ("Str", "Bytes", "Int", "Float", "DateTime", "Date", "Time")
    return [
        _datatag.AnsibleDatatagBase,
        _datatag._AnsibleTagsMapping,  # an object's tags by type: made once, then only read
        *(getattr(_datatag, f"_AnsibleTagged{v}") for v in values),
    ]


def itself(self, memo):
    return self


def apply():
    for cls in constants():
        if not hasattr(cls, "__deepcopy__"):
            cls.__deepcopy__ = itself
