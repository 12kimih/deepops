"""The roles' reading of a size: plugins/module_utils/sizes.py, the one for every reader.
"16T" | size_bytes is its bytes as Ansible's human_to_bytes read them (base 1024);
"3T" | size_bytes('quota') reads one tool's form (sizes.FORMS).
"""

import importlib.util
from pathlib import Path

# Loaded from its file: plugins/module_utils on sys.path would shadow other modules of
# the same name for the whole process (tests/python-rules).
_spec = importlib.util.spec_from_file_location(
    "deepops_sizes", Path(__file__).resolve().parents[1] / "module_utils" / "sizes.py"
)
sizes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sizes)


def size_bytes(value, form="human_to_bytes"):
    """VALUE's bytes as FORM's tool reads them (sizes.parse); a share is refused."""
    return sizes.parse(value, form)


class FilterModule:
    def filters(self):
        return {"size_bytes": size_bytes}
