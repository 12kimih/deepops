"""No run-time write takes a setting's name, and no template sits in a string of an
expression (tests/lib/setting_names.py): a register of a setting's name replaced the
path of the CDI specification for the rest of the run, and the real file was removed as
an orphan of the component's record. The repository is scanned whole, with no
exception list: the rule says which writes are a role's own.
"""

import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import setting_names  # noqa: E402


class Repository(unittest.TestCase):
    def test_no_write_takes_a_settings_name(self):
        self.assertEqual(setting_names.scan(), [])


class Check(unittest.TestCase):
    def scan(self, files):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        paths = []
        for name, text in files.items():
            path = d / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(text))
            paths.append(path)
        return [line.split(": ", 1)[1] for line in setting_names.scan(paths)]

    def test_a_register_named_as_a_setting_is_refused_anywhere(self):
        tasks = """
        - name: Check for the CDI specification
          ansible.builtin.stat:
            path: "{{ nvidia_container_toolkit_cdi_spec }}"
          register: nvidia_container_toolkit_cdi_spec
        """
        for where in ("roles/nvidia_container_toolkit_defaults/tasks/main.yml", "roles/other/tasks/main.yml"):
            with self.subTest(where=where):
                self.assertEqual(
                    self.scan({where: tasks}),
                    ["register nvidia_container_toolkit_cdi_spec writes the setting of "
                     "roles/nvidia_container_toolkit_defaults"],
                )  # fmt: skip

    def test_a_set_fact_of_a_setting_is_its_own_roles_only(self):
        tasks = """
        - ansible.builtin.set_fact:
            slurm_tmp_disk: 1
        """
        self.assertEqual(self.scan({"roles/slurm/tasks/x.yml": tasks}), [])
        self.assertEqual(
            self.scan({"roles/other/tasks/x.yml": tasks}),
            ["set_fact slurm_tmp_disk writes the setting of roles/slurm"],
        )
        play = """
        - hosts: all
          tasks:
            - ansible.builtin.set_fact:
                slurm_tmp_disk: 1
        """
        self.assertEqual(
            self.scan({"playbooks/x.yml": play}),
            ["set_fact slurm_tmp_disk writes the setting of roles/slurm"],
        )

    def test_a_scoped_value_of_a_setting_is_how_a_caller_gives_it(self):
        play = """
        - hosts: all
          vars:
            slurm_tmp_disk: 1
          roles:
            - role: slurm
              slurm_tmp_disk: 2
          tasks:
            - ansible.builtin.include_role:
                name: slurm
              vars:
                slurm_tmp_disk: 3
            - ansible.builtin.debug: {msg: "{{ slurm_tmp_disk }}"}
              loop: [1]
              loop_control: {loop_var: slurm_tmp_disk}
        """
        self.assertEqual(self.scan({"playbooks/x.yml": play}), [])

    def test_a_template_in_a_string_of_an_expression_is_refused(self):
        found = self.scan({
            "roles/demo/vars/main.yml": """
            demo_items: "{{ ['file:{{ deepops_cache_dir }}/k', 'file:' ~ deepops_cache_dir ~ '/k'] }}"
            demo_format: "{{ '{{.Id}}' }}"
            demo_brace: "{{ '{{' }}"
            demo_raw: "{% raw %}{{ '{{ x }}' }}{% endraw %}"
            """,
        })  # fmt: skip
        self.assertEqual(
            found, ["'file:{{ deepops_cache_dir }}/k' is a template in a string, never rendered"]
        )

    def test_a_brace_in_a_yaml_comment_opens_nothing(self):
        """2026-12-10: a comment's "{{" (roles/slurm/defaults) opened an expression that
        ran into the strings below it and was refused as a template in a string."""
        found = self.scan({
            "roles/demo/defaults/main.yml": """
            # a site's own Lua, whose table literals hold "{{").
            demo_a: ""
            # Sets: X={{ demo_a }}
            demo_b: ""
            demo_c: "{{ 'x' ~ demo_a }}"
            """,
        })  # fmt: skip
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
