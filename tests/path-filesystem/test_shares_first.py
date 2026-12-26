"""A role that reads or writes below a path a site may keep on a share asks the share for an
answer first (path_filesystem, answering). No module has a time of its own: a stat, a file
or a find below a hard NFS mount whose server was gone held the deploy for as long as it was,
with nothing said."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

# The settings that name a place a site may mount from another host.
SHARED = re.compile(
    r"\b(sm_prefix|sm_storage|sm_software_path|sm_module_path|sm_module_root|cuda_install_root|cuda_modroot"
    r"|miniforge_(root|modroot|prefix)|hpcsdk_install_dir|hpcsdk_tree|easybuild_prefix|easybuild_venv|scratch_space_root"
    r"|scratch_space_projects|shared_space_root|shared_space_folders_dir|people_home_root|people_dirs_root|people_data_dirs"
    r"|slurm_state_save_location|package_mirror_root|record_archive_dir|slurm_backup_destinations|model_cache_(mount|path|hub))\b"
)
# A line that hands one to a module as a place to look at or write.
USES = re.compile(
    r"^\s*(-\s+)?(path|paths|dest|src|chdir|creates|removes|argv|loop|with_items|cmd):|^\s+- \""
)
ASKS = re.compile(r"answering: true|tasks_from: tree\b")


def places():
    """{role or playbook: its task files' text} of what hands a module such a place."""
    texts = {}
    for path in [
        *tracked("roles/*/tasks/*.yml"),
        *tracked("playbooks/*.yml"),
        *tracked("playbooks/**/*.yml"),
    ]:
        rel = path.relative_to(ROOT)
        owner = "/".join(rel.parts[:2]) if rel.parts[0] == "roles" else rel.as_posix()
        texts.setdefault(owner, []).append(path.read_text())
    using = {}
    for owner, files in texts.items():
        lines = [line for text in files for line in text.splitlines() if not line.lstrip().startswith("#")]
        if any(SHARED.search(line) and USES.search(line) for line in lines):
            using[owner] = "\n".join(files)
    return using


class First(unittest.TestCase):
    def test_every_role_that_works_on_a_share_asks_it_first(self):
        using = places()
        self.assertGreater(len(using), 10, "the scan has lost its way")
        unasked = sorted(o for o, text in using.items() if not ASKS.search(text))
        self.assertEqual(unasked, [], "path_filesystem with answering: true, before the first look")


if __name__ == "__main__":
    unittest.main()
