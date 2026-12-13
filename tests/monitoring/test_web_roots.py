"""plugins/filter/web_gateway.py: the gateway's URL, and every Grafana host's in one Slack
app's manifest, read through Ansible's own hostvars (a role's defaults are not there)."""

import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
import unrecorded  # noqa: E402

web_url = in_tree.load("plugins/filter/web_gateway.py").web_url


class WebRoots(unittest.TestCase):
    def test_the_url(self):
        self.assertEqual(web_url("g.example.org", 443), "https://g.example.org/")
        self.assertEqual(web_url("g.example.org", "8443"), "https://g.example.org:8443/")
        self.assertEqual(web_url("", 443), "")

    def test_each_host_its_own_root(self):
        """Names from the inventory, templated per host; a host's own override wins; a
        host with none of its own takes this host's."""
        d = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(d)])
        (d / "inventory").write_text(
            textwrap.dedent("""\
                [servers]
                a ansible_connection=local
                b ansible_connection=local grafana_root_url=https://elsewhere.example.org/g/
                c ansible_connection=local web_gateway_server_name=
                [servers:vars]
                web_gateway_server_name={{ inventory_hostname }}.example.org
                web_gateway_port=8443
                """)
        )
        (d / "play.yml").write_text(
            textwrap.dedent("""\
                - hosts: a
                  gather_facts: false
                  tasks:
                    - ansible.builtin.debug:
                        msg: "{{ ['a', 'b', 'c'] | web_roots(hostvars, 'grafana_root_url', 'x.example.org', 443) }}"
                """)
        )
        env = unrecorded.env(ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json")
        run = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", str(d / "inventory"), str(d / "play.yml")],
            cwd=ROOT, capture_output=True, text=True, env=env, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
        msg = json.loads(run.stdout)["plays"][0]["tasks"][0]["hosts"]["a"]["msg"]
        self.assertEqual(msg, ["https://a.example.org:8443/", "https://elsewhere.example.org/g/", ""])


if __name__ == "__main__":
    unittest.main()
