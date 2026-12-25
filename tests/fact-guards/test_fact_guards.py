"""No task reads a fact that an earlier task set only under a condition the read does not
stand under (tests/lib/fact_guards.py): a skipped set_fact leaves the name undefined, and
the read fails on every host where the condition was false. tasks_from: absent did so on
every host with nothing left to remove; lint and the tests of the other cases passed.

The repository is scanned whole; each finding judged false is listed below with why the
name is defined there after all, and an entry that excuses nothing fails.
"""

import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import fact_guards  # noqa: E402
from repo_scan import Scan  # noqa: E402

# (file, fact): why the name is defined at every read the check reports.
ACCEPTED = {
    ("roles/maintenance/tasks/stateful_before.yml", "maintenance_stateful_changed"): (
        "set by the task above it in the same file, on both families; upgrade.yml includes the file "
        "once in each family's block, and the check holds a read to the first's condition"
    ),
    ("roles/maintenance/tasks/stateful_before.yml", "maintenance_stateful_state"): (
        "registered by the task above it in the same block, on both families, as above"
    ),
    ("roles/host_baseline/tasks/sysctl_distribution.yml", "host_baseline_sysctl_dropped"): (
        "set in a loop over the results of two loops over host_baseline_sysctl_changed.stdout_lines, "
        "which the enclosing block's when holds non-empty"
    ),
    ("roles/nvidia-dgx-firmware/tasks/main.yml", "fw_update_json"): (
        "read under nv_fw_power_cycle_needed, which is set only where fw_update_json.FirmwareLoadAction is defined"
    ),
    ("roles/nvidia-dgx-firmware/tasks/update-firmware.yml", "fw_update_json"): (
        "read under nv_fw_power_cycle_needed, which is set only where fw_update_json.FirmwareLoadAction is defined"
    ),
}


class Repository(unittest.TestCase):
    def test_no_unguarded_read_of_a_conditional_fact(self):
        scan = Scan(allowlist=ACCEPTED, minimum=1)
        found = fact_guards.scan()
        scan.files = len(fact_guards.ansible_files())
        left = [
            fact_guards.render(f)
            for (where, _, var), f in sorted(found.items())
            if not scan.excuse((where, var))
        ]
        self.assertEqual(left, [], "set the fact on every path, or read it under its condition")
        scan.check(self)


class Check(unittest.TestCase):
    """The check on small task files of a role of its own."""

    def scan(self, tasks, files=None):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        role = d / "roles" / "demo"
        for name, text in {"tasks/main.yml": tasks, **(files or {})}.items():
            (role / name).parent.mkdir(parents=True, exist_ok=True)
            (role / name).write_text(textwrap.dedent(text))
        return sorted((line, var) for (_, line, var) in fact_guards.scan([role / "tasks" / "main.yml"]))

    def test_a_read_outside_the_setting_guard_is_found(self):
        # The shape tasks_from: absent had: the fact noted only when something is
        # present, read under a when of its own.
        tasks = """
        - name: Note what goes
          ansible.builtin.set_fact:
            removal: "{{ present }}"
          when: present | length > 0
        - name: Report it
          ansible.builtin.debug:
            msg: "{{ removal }}"
          when:
            - ansible_facts.os_family == 'Debian'
            - removal | length > 0
        """
        self.assertEqual(self.scan(tasks), [(6, "removal")])

    def test_one_block_guard_holds_every_read(self):
        tasks = """
        - name: Remove what is present
          when: present | length > 0
          block:
            - name: Note what goes
              ansible.builtin.set_fact:
                removal: "{{ present }}"
            - name: Report it
              ansible.builtin.debug:
                msg: "{{ removal }}"
              when: removal | length > 0
        """
        self.assertEqual(self.scan(tasks), [])

    def test_the_same_condition_in_any_spelling_holds(self):
        tasks = """
        - ansible.builtin.set_fact:
            removal: "{{ present }}"
          when: (present | length > 0)
        - ansible.builtin.debug:
            msg: "{{ removal }}"
          when: present and other
        - ansible.builtin.debug:
            msg: "{{ removal }}"
          when: [other, present | length > 0]
        """
        self.assertEqual(self.scan(tasks), [])

    def test_a_when_reads_only_under_the_parts_before_it(self):
        tasks = """
        - ansible.builtin.set_fact:
            removal: []
          when: a
        - ansible.builtin.debug: {msg: x}
          when: [removal | length > 0, a]
        - ansible.builtin.debug: {msg: x}
          when: removal | length > 0 and a
        - ansible.builtin.debug: {msg: x}
          when: [a, removal | length > 0]
        - ansible.builtin.debug: {msg: x}
          when: a and removal | length > 0
        """
        self.assertEqual(self.scan(tasks), [(5, "removal"), (7, "removal")])

    def test_one_side_of_an_or_holds_it(self):
        tasks = """
        - ansible.builtin.set_fact:
            now: 1
          when: (a | length > 0) or (b is not none)
        - ansible.builtin.debug: {msg: "{{ now }}"}
          when: a | length > 0
        - ansible.builtin.debug: {msg: "{{ now }}"}
          when: c
        """
        self.assertEqual(self.scan(tasks), [(7, "now")])

    def test_a_condition_and_its_negation_together_hold_everywhere(self):
        tasks = """
        - ansible.builtin.set_fact: method=sudo
          when: sudo.rc == 0
        - ansible.builtin.set_fact: method=su
          when: sudo.rc != 0
        - ansible.builtin.debug: {msg: "{{ method }}"}
        """
        self.assertEqual(self.scan(tasks), [])

    def test_a_guarded_read_is_safe(self):
        tasks = """
        - ansible.builtin.set_fact:
            seen: {}
          when: a
        - ansible.builtin.debug: {msg: "{{ seen | default({}) }}"}
        - ansible.builtin.debug: {msg: "{{ seen.x }}"}
          when: seen.x is defined
        - ansible.builtin.debug: {msg: "{{ seen }}"}
          when: seen | default([]) | length > 0
        - ansible.builtin.fail: {msg: "{{ seen }}"}
          when: seen | default(true)
        """
        self.assertEqual(self.scan(tasks), [(10, "seen")])

    def test_a_skipped_register_is_defined_a_skipped_include_registers_nothing(self):
        tasks = """
        - ansible.builtin.command: "true"
          register: plain
          when: a
        - ansible.builtin.include_tasks: inner.yml
          when: a
        - ansible.builtin.debug: {msg: "{{ plain.rc }}"}
        - ansible.builtin.debug: {msg: "{{ inner.rc }}"}
        """
        inner = """
        - ansible.builtin.command: "true"
          register: inner
        - ansible.builtin.debug: {msg: "{{ inner.rc }}"}
        """
        self.assertEqual(self.scan(tasks, {"tasks/inner.yml": inner}), [(8, "inner")])

    def test_a_loop_a_rescue_and_a_block_body_set_conditionally(self):
        tasks = """
        - ansible.builtin.set_fact:
            looped: "{{ item }}"
          loop: "{{ things }}"
        - ansible.builtin.debug: {msg: "{{ looped }}"}
        - block:
            - ansible.builtin.command: "false"
            - ansible.builtin.set_fact:
                body: 1
          rescue:
            - ansible.builtin.set_fact:
                failure: 1
          always:
            - ansible.builtin.debug: {msg: "{{ body }}"}
        - ansible.builtin.debug: {msg: "{{ failure }}"}
        - ansible.builtin.debug: {msg: "{{ body }}"}
        - ansible.builtin.fail: {msg: "{{ failure }}"}
          when: failure is defined
        """
        self.assertEqual(self.scan(tasks), [(5, "looped"), (14, "body"), (15, "failure"), (16, "body")])

    def test_a_fail_on_the_name_undefined_defines_it_past_it(self):
        tasks = """
        - ansible.builtin.set_fact:
            platform: "{{ item }}"
          loop: "{{ platforms }}"
          when: item.match
        - ansible.builtin.fail: {msg: unsupported}
          when: platform is not defined
        - ansible.builtin.debug: {msg: "{{ platform.name }}"}
        """
        self.assertEqual(self.scan(tasks), [])

    def test_a_rendered_template_reads_under_its_ifs(self):
        tasks = """
        - ansible.builtin.set_fact:
            gid: 5
          when: socket | length > 0
        - ansible.builtin.template:
            src: a.j2
            dest: /nonexistent/a
        - ansible.builtin.template:
            src: b.j2
            dest: /nonexistent/b
        - ansible.builtin.debug:
            msg: "{{ ['--group-add ' ~ gid] if socket else [] }}"
        """
        found = self.scan(tasks, {"templates/a.j2": "{% if socket %}\ngid = {{ gid }}\n{% endif %}\n",
                                  "templates/b.j2": "gid = {{ gid }}\n"})  # fmt: skip
        self.assertEqual(found, [(0, "gid")])

    def test_a_role_default_and_the_tasks_own_result_are_no_reads_of_a_fact(self):
        tasks = """
        - ansible.builtin.set_fact:
            demo_value: 1
            upgrade: "{{ x }}"
          changed_when: upgrade
          when: a
        - ansible.builtin.debug: {msg: "{{ demo_value }}"}
        """
        self.assertEqual(self.scan(tasks, {"defaults/main.yml": "demo_value: 0\n"}), [])

    def test_it_finds_the_defect_of_the_commit_that_had_it(self):
        old = subprocess.run(["git", "show", "82a63019:roles/host_baseline/tasks/absent.yml"], cwd=ROOT,
                             capture_output=True, text=True)  # fmt: skip
        if old.returncode != 0:
            self.skipTest("the commit is not in this clone")
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        path = d / "roles" / "host_baseline" / "tasks" / "absent.yml"
        path.parent.mkdir(parents=True)
        path.write_text(old.stdout)
        found = {(line, var) for (_, line, var) in fact_guards.scan([path])}
        self.assertIn((206, "host_baseline_removal"), found)  # Report the packages that will be removed


if __name__ == "__main__":
    unittest.main()
