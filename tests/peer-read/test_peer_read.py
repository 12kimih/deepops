"""roles/peer_read and its three readers, run for real on localhost with one peer that
cannot be reached (ssh through ProxyCommand=false: no packet leaves): the read goes on
for every other host and names the unread peer; MAC binding compares only facts read in
this run and keeps an unread host's declared binding; host-based trust and root's
authorized_keys keep an unread peer's lines as they are (under --check --diff: the files
are root's on a host). Each reader in its act, converged and refuse cases."""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import host_guard  # noqa: E402
import controller_platform  # noqa: E402
import in_tree  # noqa: E402
import sandbox_path  # noqa: E402

peer_read_f = in_tree.load("plugins/filter/peer_read.py")
networks_f = in_tree.load("plugins/filter/networks.py")

PY = shutil.which("python3") or sys.executable
SSH = host_guard.real("ssh") or "ssh"  # past the guard: with ProxyCommand=false nothing is reached
INVENTORY = f"""
[all]
h1 ansible_connection=local ansible_python_interpreter={PY} ansible_host=127.0.0.1 cluster_address=127.0.0.1
h3 ansible_connection=ssh ansible_host=127.0.0.3 ansible_ssh_common_args='-o ProxyCommand=false' ansible_ssh_executable={SSH} ansible_python_interpreter={PY}

[members]
h1
h3
"""
PEER_PLAY = """
- hosts: all
  gather_facts: false
  module_defaults: {ansible.builtin.setup: &own {fact_path: /nonexistent}, read_facts: *own}  # not this host's own
  tasks:
    - ansible.builtin.include_role:
        name: peer_read
      vars:
        peer_read_hosts: "{{ groups['all'] }}"
        peer_read_facts: "{{ facts }}"
        peer_read_argv: "{{ argv }}"
        peer_read_what: the test peers
    - ansible.builtin.debug:
        msg: "RESULT={{ {'done': peer_read_done, 'unread': peer_read_unread, 'output': peer_read_output | dictsort | map('first') | list,
                          'h1_interfaces': (peer_read_output.h1.interfaces | default([]) | length > 0) if facts else false} | to_json | b64encode }}"
"""
ORDER_PLAY = f"""
- hosts: h1
  gather_facts: false
  vars_files: [{ROOT}/roles/peer_read/vars/main.yml]
  tasks:
    - ansible.builtin.debug:
        msg: "RESULT={{{{ _peer_read_order | to_json | b64encode }}}}"
"""
MAC_PLAY = f"""
- hosts: all
  gather_facts: false
  module_defaults: {{ansible.builtin.setup: &own {{fact_path: /nonexistent}}, read_facts: *own}}  # not this host's own
  roles: [network_defaults, deepops_paths]
  vars_files: [{ROOT}/roles/ingress_policy/vars/main.yml]
  tasks:
    - ansible.builtin.include_tasks: {ROOT}/roles/ingress_policy/tasks/read_hosts.yml
    - ansible.builtin.include_tasks: {ROOT}/roles/ingress_policy/tasks/mac_check.yml
    - ansible.builtin.debug:
        msg: "PASSED"
"""
SSHD_PLAY = """
- hosts: all
  gather_facts: false
  module_defaults: {ansible.builtin.setup: &own {fact_path: /nonexistent}, read_facts: *own}  # not this host's own
  tasks:
    - ansible.builtin.include_role:
        name: sshd
        tasks_from: hostbased
"""
HOSTS_PLAY = """
- hosts: all
  gather_facts: false
  module_defaults: {ansible.builtin.setup: &own {fact_path: /nonexistent}, read_facts: *own}  # not this host's own
  roles: [deepops_hosts]
"""
ROOT_PLAY = """
- hosts: all
  gather_facts: false
  module_defaults: {ansible.builtin.setup: &own {fact_path: /nonexistent}, read_facts: *own}  # not this host's own
  tasks:
    - ansible.builtin.include_role:
        name: root_access
"""


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        (self.base / "inventory").write_text(INVENTORY)

    def names(self):
        """A directory with a getent that asks this host's files alone for a host's names:
        the resolver behind them is another on each host, and may be the network's."""
        getent = self.base / "names" / "getent"
        if not getent.exists():
            getent.parent.mkdir()
            getent.write_text(f'#!/bin/sh\nexec {sandbox_path.system("getent")} -s hosts:files "$@"\n')
            getent.chmod(0o755)
        return getent.parent

    def play(self, text, *args, check=False, **extra):
        (self.base / "play.yml").write_text(text)
        argv = [
            "ansible-playbook",
            "-i",
            str(self.base / "inventory"),
            str(self.base / "play.yml"),
            "-l",
            "h1",
        ]
        argv += ["--check", "--diff"] if check else []
        done = subprocess.run(
            [*argv, *args, "-e", json.dumps(extra)],
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles"), PATH=f"{self.names()}:{os.environ['PATH']}"),
        )  # fmt: skip
        return done

    @staticmethod
    def after(out, path):
        """The content --check --diff shows a file would get, [] when it shows no change."""
        lines, inside = [], False
        for line in out.splitlines():
            if line.startswith(f"--- before: {path}"):
                inside = True
            elif inside and (line.startswith("+++ after") or line.startswith("@@") or line.startswith("\\")):
                continue
            elif inside and line[:1] in ("+", " ", "-"):
                if line[:1] != "-":
                    lines.append(line[1:])
            elif inside:
                break
        return lines

    def ok(self, text, **kwargs):
        done = self.play(text, **kwargs)
        self.assertEqual(done.returncode, 0, done.stdout[-4000:] + done.stderr[-2000:])
        self.assertIn("ok=", done.stdout)
        return done.stdout + done.stderr  # warnings go to stderr


class PeerRead(Run):
    def result(self, out):
        line = next(line for line in out.splitlines() if "RESULT=" in line)
        return json.loads(base64.b64decode(re.search(r"RESULT=([A-Za-z0-9+/=]+)", line).group(1)))

    def test_facts_go_on_past_an_unreachable_peer(self):
        out = self.ok(PEER_PLAY, facts=["network"], argv=[])
        got = self.result(out)
        self.assertEqual((got["done"], got["unread"], got["output"]), (["h1"], ["h3"], ["h1"]))
        self.assertTrue(got["h1_interfaces"])  # named as hostvars names facts (no ansible_ prefix)
        self.assertIn("could not be read in this run", out)

    def test_the_peers_are_read_in_the_callers_order(self):
        """An order of the read's own is another in every run, and so is what is written of it."""
        hosts = [f"p{n}" for n in (7, 3, 9, 1, 8, 2, 6, 4, 5)]
        out = self.ok(ORDER_PLAY, peer_read_hosts=hosts)
        self.assertEqual(self.result(out), hosts)

    def test_an_image_reads_its_server_without_ssh_and_the_others_as_they_are(self):
        """2026-12-16: the image play runs on the server as root, and the server refuses
        root's SSH: its addresses were left out of the image's ingress policy."""
        with open(self.base / "inventory", "a") as out:
            out.write("\n[warewulf-image]\nh1\n\n[warewulf-server]\nh0\n")
        text = (self.base / "inventory").read_text()
        h3 = next(line for line in text.splitlines() if line.startswith("h3 "))
        (self.base / "inventory").write_text(
            text.replace("[all]\n", "[all]\n" + h3.replace("h3 ", "h0 ", 1) + "\n")
        )
        for how in ({"facts": ["network"], "argv": []}, {"facts": [], "argv": ["hostname"]}):
            got = self.result(self.ok(PEER_PLAY, **how))
            self.assertEqual((got["done"], got["unread"]), (["h0", "h1"], ["h3"]), how)

    def test_the_plays_hosts_keep_their_own_facts(self):
        """A delegated setup in a run_once loop made every host of the play the last peer:
        nodes were given another node's network cards, and the fact cache its names."""
        # Every peer answers: Ansible drops the facts of a loop with one unreachable.
        (self.base / "inventory").write_text(INVENTORY.partition("\nh3 ")[0] + "\n")
        play = (
            PEER_PLAY
            + """
    - ansible.builtin.debug:
        msg: "OWN={{ ansible_facts | default({}) | list }} PEERS={{ hostvars.h1.ansible_facts | default({}) | list }}"
"""
        )
        self.assertIn("OWN=[] PEERS=[]", self.ok(play, facts=["network"], argv=[]))

    def test_a_command_that_fails_is_unread_too(self):
        got = self.result(self.ok(PEER_PLAY, facts=[], argv=["sh", "-c", "echo hello"]))
        self.assertEqual((got["done"], got["unread"]), (["h1"], ["h3"]))
        got = self.result(self.ok(PEER_PLAY, facts=[], argv=["sh", "-c", "exit 3"]))
        self.assertEqual((got["done"], got["unread"]), ([], ["h1", "h3"]))

    def test_a_peer_whose_become_fails_is_unread_and_stops_no_one(self):
        # sudo refusing the play's become on one peer (no password for it there), by a
        # stand-in: no sudo runs.
        sudo = self.base / "fakesudo"
        sudo.write_text("#!/bin/sh\necho 'sudo: a password is required' >&2\nexit 1\n")
        sudo.chmod(0o755)
        (self.base / "inventory").write_text(
            INVENTORY + f"\n[broken]\nh2 ansible_connection=local ansible_python_interpreter={PY} "
            f"ansible_become=true ansible_become_exe={sudo}\n"
        )
        for kind in ({"facts": ["network"], "argv": []}, {"facts": [], "argv": ["true"]}):
            with self.subTest(kind=kind):
                out = self.ok(PEER_PLAY, **kind)
                got = self.result(out)
                self.assertEqual(
                    (got["done"], got["unread"]), (["h1"], ["h3", "h2"]), "as the caller lists them"
                )

    def test_one_kind_of_read(self):
        done = self.play(PEER_PLAY, facts=["network"], argv=["true"])
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("either peer_read_facts", done.stdout)


def local_card():
    """(address, MAC) of an interface of this host with an IPv4 address and a MAC (the
    facts leave out an all-zero one, as loopback's), or None."""
    links = json.loads(subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True).stdout or "[]")
    for link in links:
        mac = link.get("address") or ""
        if link.get("link_type") != "ether" or not mac or mac == "00:00:00:00:00:00":
            continue
        for info in link.get("addr_info") or []:
            if info.get("family") == "inet":
                return info["local"], mac
    return None


class MacBinding(Run):
    def setUp(self):
        super().setUp()
        card = local_card()
        if not card:
            self.skipTest("this host has no interface with an IPv4 address and a MAC")
        self.address, self.mac = card

    def test_act_and_converged_bind_the_host_read_and_keep_the_unread_one(self):
        for _ in range(2):  # read-only: the second run is the converged one
            out = self.ok(MAC_PLAY, h1_mac=self.mac)
            self.assertIn("PASSED", out)
            self.assertIn("MAC binding keeps the declared cluster_mac of h3", out)

    def test_refuses_a_declared_mac_the_card_does_not_have(self):
        done = self.play(MAC_PLAY, h1_mac="aa:bb:cc:dd:ee:01")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(
            f"h1: {self.address} is on MAC {self.mac}, cluster_mac says aa:bb:cc:dd:ee:01", done.stdout
        )

    def play(self, text, *args, check=False, h1_mac="", **extra):
        inventory = INVENTORY.replace(
            "ansible_host=127.0.0.1 cluster_address=127.0.0.1",
            f"ansible_host={self.address} cluster_address={self.address} cluster_mac={h1_mac}",
        ).replace("ansible_host=127.0.0.3 ", "ansible_host=127.0.0.3 cluster_mac=aa:bb:cc:dd:ee:03 ")
        (self.base / "inventory").write_text(inventory)
        nets = {"cluster_networks": [f"{self.address}/32", "127.0.0.0/8"]}
        return super().play(text, *args, check=check, **{**nets, **extra})


class Kept(unittest.TestCase):
    """The one reading of what a host the run could not read keeps (peer_kept), and the
    hosts file's part of each host it is read from."""

    def test_only_the_unread_hosts_keep_and_only_what_the_file_gives(self):
        installed = {"h1": "old", "h3": "kept", "gone": "x"}
        self.assertEqual(peer_read_f.peer_kept(installed, ["h3", "h4"]), {"h3": "kept"})
        self.assertEqual(peer_read_f.peer_kept({}, ["h3"]), {})
        self.assertEqual(peer_read_f.peer_kept(installed, None), {})

    def test_facts_read_now_come_first_then_the_runs(self):
        hostvars = {
            "h1": {"ansible_facts": {"ansible_local": {"a": 1}}},
            "h2": {"ansible_facts": {"ansible_local": {"a": 2}}},
        }
        output = {"h2": {"ansible_local": {"a": 3}}}
        self.assertEqual(peer_read_f.peer_facts(output, ["h1", "h2", "h3"], hostvars, "ansible_local"),
                         {"h1": {"a": 1}, "h2": {"a": 3}, "h3": {}})  # fmt: skip

    def test_the_hosts_file_blocks_are_each_hosts_address_lines(self):
        text = textwrap.dedent("""\
            # Hosts file -- Don't edit manually!
            127.0.0.1  localhost.localdomain  localhost
            #
            # Hosts managed by Ansible
            #
            # h1
            192.0.2.1    h1
            192.0.2.9    h1-ib0
            # h2 (skipped: it could not be read, was not listed before and has no inventory address in cluster_networks)
            # h3
            192.0.2.3    h3

            # Custom entries
            198.51.100.1  other
            """)  # fmt: skip
        self.assertEqual(networks_f.hosts_file_blocks(text),
                         {"h1": "# h1\n192.0.2.1    h1\n192.0.2.9    h1-ib0\n", "h3": "# h3\n192.0.2.3    h3\n"})  # fmt: skip
        self.assertEqual(networks_f.hosts_file_blocks(""), {})


@controller_platform.ported("deepops_hosts")
class HostsFile(Run):
    """/etc/hosts lists the host read now from its interfaces, keeps the unread one's lines
    from the part in place and drops a host no longer listed; an unread host it never
    listed is at its inventory address, or without one said so, and the run goes on."""

    def run_role(self, **settings):
        return self.play(HOSTS_PLAY, check=True, hosts_add_ansible_managed_hosts=True,
                         hosts_fragments_dir=str(self.base), hosts_file=str(self.base / "hosts"),
                         hosts_exclude_interfaces=["lo"], **settings)  # fmt: skip

    def test_the_unread_host_keeps_its_lines(self):
        part = self.base / "00-deepops.hosts"
        part.write_text(
            "#\n# Hosts managed by Ansible\n#\n# h3\n127.0.0.3    h3\n# gone\n127.0.0.9    gone\n"
        )
        done = self.run_role()
        self.assertEqual(done.returncode, 0, done.stdout[-4000:])
        after = self.after(done.stdout, part)
        self.assertIn("# h1", after)  # read now
        self.assertIn("127.0.0.3    h3", after)  # kept as it was
        self.assertNotIn("127.0.0.9    gone", after)  # no longer listed: goes

    def test_an_unread_host_never_listed_is_at_its_inventory_address(self):
        """A node down as it joined was left out of one host's file, which counted as deployed:
        that host could not mount what the node serves (2026-12-28)."""
        part = self.base / "00-deepops.hosts"
        part.write_text("#\n# Hosts managed by Ansible\n#\n")
        done = self.run_role(cluster_networks=["127.0.0.0/8"])
        self.assertEqual(done.returncode, 0, done.stdout[-4000:])
        after = self.after(done.stdout, part)
        self.assertEqual(after[after.index("# h3") + 1].split(), ["127.0.0.3", "h3"])

    def test_an_unread_host_never_listed_is_said_so(self):
        part = self.base / "00-deepops.hosts"
        part.write_text("#\n# Hosts managed by Ansible\n#\n")
        done = self.run_role()
        self.assertEqual(done.returncode, 0, done.stdout[-4000:])
        self.assertIn(
            "# h3 (skipped: it could not be read, was not listed before and has no inventory address in cluster_networks)",
            self.after(done.stdout, part),
        )


@controller_platform.ported("sshd")
class HostBased(Run):
    def setUp(self):
        super().setUp()
        if not any(Path("/etc/ssh").glob("ssh_host_*_key.pub")):
            self.skipTest("this host has no SSH host keys to read")
        self.known, self.equiv = self.base / "ssh_known_hosts", self.base / "shosts.equiv"
        self.known.write_text(
            "h3,127.0.0.3 ssh-ed25519 AAAAkeptKeyOfh3\ngone,127.0.0.9 ssh-ed25519 AAAAgone\n"
        )
        self.equiv.write_text("127.0.0.3 -root\n127.0.0.3\nh3\ngone\n")

    def run_role(self):
        return self.play(SSHD_PLAY, check=True, cluster_networks=["127.0.0.0/8"], sshd_hostbased_group="members",
                         sshd_hostbased_known_hosts=str(self.known), sshd_hostbased_equiv=str(self.equiv),
                         sshd_hostbased_client_file=str(self.base / "20-hostbased.conf"),
                         sshd_hostbased_exclude_users=["root"])  # fmt: skip

    def test_act_writes_the_read_member_and_keeps_the_unread_one(self):
        done = self.run_role()
        self.assertEqual(done.returncode, 0, done.stdout[-4000:])
        known = self.after(done.stdout, self.known)
        self.assertTrue(
            any(re.match(r"h1,([^ ]*,)?127\.0\.0\.1(,[^ ]*)? ssh-ed25519 ", line) for line in known), known
        )  # read now
        self.assertIn("h3,127.0.0.3 ssh-ed25519 AAAAkeptKeyOfh3", known)  # kept as it was
        self.assertNotIn("gone,127.0.0.9 ssh-ed25519 AAAAgone", known)  # no member: goes
        equiv = self.after(done.stdout, self.equiv)
        for line in ("127.0.0.1 -root", "h1", "127.0.0.3 -root", "127.0.0.3", "h3"):
            self.assertIn(line, equiv)
        self.assertNotIn("gone", equiv)

    def test_every_address_in_the_networks_and_its_names_in_each_file(self):
        """A second cluster network (IPoIB): a member is trusted from, and reached by, each
        of its addresses there and the names this host resolves them to."""
        card = local_card()
        if not card:
            self.skipTest("this host has no interface with an IPv4 address and a MAC")
        done = self.play(SSHD_PLAY, check=True, cluster_networks=["127.0.0.0/8", f"{card[0]}/32"],
                         sshd_hostbased_group="members", sshd_hostbased_known_hosts=str(self.known),
                         sshd_hostbased_equiv=str(self.equiv),
                         sshd_hostbased_client_file=str(self.base / "20-hostbased.conf"),
                         sshd_hostbased_exclude_users=["root"])  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-4000:])
        names = next(
            line.split()[0] for line in self.after(done.stdout, self.known) if line.startswith("h1,")
        )
        self.assertLessEqual({"h1", "127.0.0.1", card[0], "localhost"}, set(names.split(",")))
        equiv = self.after(done.stdout, self.equiv)
        for line in ("127.0.0.1 -root", "127.0.0.1", f"{card[0]} -root", card[0], "localhost"):
            self.assertIn(line, equiv)
        host = next(line[1:] for line in done.stdout.splitlines() if line.startswith("+Host "))  # a new file
        # h3, not read in this run, is offered host-based logins as before.
        self.assertEqual(host.split()[1:], [*names.split(","), "h3", "127.0.0.3"])

    def test_converged_files_change_nothing(self):
        first = self.run_role().stdout
        self.known.write_text("\n".join(self.after(first, self.known)) + "\n")
        self.equiv.write_text("\n".join(self.after(first, self.equiv)) + "\n")
        second = self.run_role()
        self.assertEqual(second.returncode, 0, second.stdout[-3000:])
        self.assertEqual(self.after(second.stdout, self.known), [])
        self.assertEqual(self.after(second.stdout, self.equiv), [])

    def test_refuses_a_member_read_without_an_address(self):
        done = self.play(SSHD_PLAY, check=True, cluster_networks=["10.255.255.0/24"], sshd_hostbased_group="members",
                         sshd_hostbased_known_hosts=str(self.known), sshd_hostbased_equiv=str(self.equiv),
                         sshd_hostbased_client_file=str(self.base / "20-hostbased.conf"))  # fmt: skip
        # h1's pinned cluster_address is outside these networks only in name: it is
        # pinned, so drop it to make h1 have none.
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        (self.base / "inventory").write_text(INVENTORY.replace(" cluster_address=127.0.0.1", ""))
        done = self.play(SSHD_PLAY, check=True, cluster_networks=["10.255.255.0/24"], sshd_hostbased_group="members",
                         sshd_hostbased_known_hosts=str(self.known), sshd_hostbased_equiv=str(self.equiv),
                         sshd_hostbased_client_file=str(self.base / "20-hostbased.conf"))  # fmt: skip
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("an address in cluster_networks for every member read (none for: h1)", done.stdout)


class RootAccess(Run):
    INVENTORY = textwrap.dedent("""
        [all]
        h1 ansible_connection=local ansible_python_interpreter={py} ansible_host=127.0.0.1
        bg1 ansible_connection=local ansible_python_interpreter={py} ansible_host=127.0.0.1
        bg3 ansible_connection=ssh ansible_host=127.0.0.3 ansible_ssh_common_args='-o ProxyCommand=false' ansible_ssh_executable={SSH} ansible_python_interpreter={py}
        """).format(py=PY, SSH=SSH)  # fmt: skip

    def setUp(self):
        super().setUp()
        (self.base / "inventory").write_text(self.INVENTORY)
        self.dir = self.base / "root-ssh"
        self.dir.mkdir()
        (self.dir / "authorized_keys").write_text(
            'from="127.0.0.3" ssh-ed25519 AAAAkeptKeyOfbg3 root@bg3\nfrom="10.9.9.9" ssh-ed25519 AAAAgone root@gone\n'
        )

    def run_role(self, hosts=("bg1", "bg3")):
        return self.play(
            ROOT_PLAY, check=True, root_access_from_hosts=list(hosts), _root_access_dir=str(self.dir)
        )

    def test_act_and_converged(self):
        (self.dir / "id_ed25519.pub").write_text("ssh-ed25519 AAAAbg1 root@bg1\n")
        keys = self.dir / "authorized_keys"
        done = self.run_role()
        self.assertEqual(done.returncode, 0, done.stdout[-4000:])
        self.assertEqual(
            self.after(done.stdout, keys),
            ["# Managed by roles/root_access: root on bg1, bg3 only.",
             'from="127.0.0.1" ssh-ed25519 AAAAbg1 root@bg1',  # read now
             'from="127.0.0.3" ssh-ed25519 AAAAkeptKeyOfbg3 root@bg3'],  # kept; 10.9.9.9 goes
        )  # fmt: skip
        self.assertIn("could not be read in this run", done.stdout + done.stderr)
        keys.write_text("\n".join(self.after(done.stdout, keys)) + "\n")
        again = self.run_role()
        self.assertEqual(again.returncode, 0, again.stdout[-3000:])
        self.assertEqual(self.after(again.stdout, keys), [])

    def test_no_break_glass_host_read_changes_nothing_or_refuses(self):
        keys = self.dir / "authorized_keys"
        kept = 'from="127.0.0.3" ssh-ed25519 AAAAkeptKeyOfbg3 root@bg3\n'
        keys.write_text("# Managed by roles/root_access: root on bg3 only.\n" + kept)
        same = self.run_role(["bg3"])
        self.assertEqual(same.returncode, 0, same.stdout[-3000:])
        self.assertEqual(self.after(same.stdout, keys), [])
        keys.write_text(keys.read_text() + 'from="10.9.9.9" ssh-ed25519 AAAAhand root@hand\n')
        refused = self.run_role(["bg3"])
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("None of the break-glass hosts (bg3) could be read", " ".join(refused.stdout.split()))

    def login(self, user, client, key):
        """Run the role as if this run had logged in as USER from CLIENT with KEY (a
        .pub path): id and journalctl stand in for the host's, SSH_CONNECTION is the
        session's."""
        fake = self.base / "bin"
        fake.mkdir(exist_ok=True)
        fp = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", str(key)], capture_output=True,
                            text=True, check=True).stdout.split()[1]  # fmt: skip
        for name, text in (("id", f"echo {user}"),
                           ("journalctl", f"echo 'Accepted publickey for {user} from {client} port 50000 ssh2: ED25519 {fp}'")):  # fmt: skip
            (fake / name).write_text(f"#!/bin/sh\n{text}\n")
            (fake / name).chmod(0o755)
        play = ROOT_PLAY.replace("  tasks:", f"  environment: {{PATH: '{fake}:{{{{ lookup(\"env\", \"PATH\") }}}}'}}\n  tasks:")  # fmt: skip
        (self.base / "play.yml").write_text(play)
        # One platform every host matches, the role ported to it: the suite may run on a
        # platform the role is not ported to, and under --check nothing changes the host.
        extra = {"root_access_from_hosts": ["bg1"], "_root_access_dir": str(self.dir),
                 "deepops_platforms": {"any": {"name": "any", "facts": {}, "pending": []}}}  # fmt: skip
        argv = ["ansible-playbook", "-i", str(self.base / "inventory"), str(self.base / "play.yml"), "-l", "h1",
                "--check", "--diff", "-e", json.dumps(extra)]  # fmt: skip
        return subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
            env={**unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles")),
                 "SSH_CONNECTION": f"{client} 50000 127.0.0.9 22"},
        )  # fmt: skip

    def test_a_run_that_logs_in_as_root_keeps_its_own_key_or_is_refused(self):
        """root's authorized_keys was rewritten whole with no look at the key the run
        itself came in by: a run as root by another key, or from another address,
        cut itself and every later run off."""
        keys = self.base / "keys"
        keys.mkdir()
        for name in ("bg1", "other"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(keys / name)],
                           check=True)  # fmt: skip
        (self.dir / "id_ed25519.pub").write_text((keys / "bg1.pub").read_text())
        kept = self.login("root", "127.0.0.1", keys / "bg1.pub")  # bg1's key from bg1's address
        self.assertEqual(kept.returncode, 0, kept.stdout[-3000:] + kept.stderr[-3000:])
        for client, key in (("127.0.0.1", "other"), ("192.0.2.50", "bg1")):
            with self.subTest(client=client, key=key):
                refused = self.login("root", client, keys / f"{key}.pub")
                self.assertNotEqual(refused.returncode, 0, refused.stdout[-3000:])
                self.assertIn("the run would cut itself off", " ".join(refused.stdout.split()))
        # A login as another user comes in by its own keys.
        self.assertEqual(self.login("op", "192.0.2.50", keys / "other.pub").returncode, 0)

    def test_refuses_when_no_key_is_read_or_kept(self):
        (self.dir / "authorized_keys").write_text('from="10.9.9.9" ssh-ed25519 AAAAgone root@gone\n')
        done = self.run_role()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Writing an empty authorized_keys would", done.stdout)


if __name__ == "__main__":
    unittest.main()
