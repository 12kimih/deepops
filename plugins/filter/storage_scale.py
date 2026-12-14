"""IBM Storage Scale listings, read from their -Y output (plugins/module_utils/storage_scale.py).

text | storage_scale_filesets      -> {name: {status, path, inode_space, inode_space_owner,
                                        max_inodes, alloc_inodes, comment}}
                                       (`mmlsfileset DEVICE -L -Y`)
text | storage_scale_fileset_quota -> {block_soft, block_hard} in bytes, 0 for none
                                       (`mmlsquota -j FILESET -Y DEVICE`)
"""

import sys
from pathlib import Path

from ansible.errors import AnsibleFilterError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
import storage_scale  # noqa: E402


def _read(parse, text):
    try:
        return parse(text)
    except ValueError as err:
        raise AnsibleFilterError(f"Storage Scale -Y output: {err}") from err


def storage_scale_filesets(text):
    return _read(storage_scale.filesets, text)


def storage_scale_fileset_quota(text):
    return _read(storage_scale.fileset_quota, text)


class FilterModule:
    def filters(self):
        return {
            "storage_scale_filesets": storage_scale_filesets,
            "storage_scale_fileset_quota": storage_scale_fileset_quota,
        }
