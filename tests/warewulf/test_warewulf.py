"""plugins/filter/warewulf.py: Warewulf's node registry from the inventory, its images."""

import json
import re
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "scripts" / "deepops")]
import bounds  # noqa: E402
import in_tree  # noqa: E402
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402
from ansible_yaml import condition, render, role_variables  # noqa: E402

_ww = in_tree.load("plugins/filter/warewulf.py")

REF = "ghcr.io/warewulf/warewulf-rockylinux:9.9@sha256:" + "a" * 64


class Images(unittest.TestCase):
    def test_the_name_is_the_repository_and_the_tag(self):
        self.assertEqual(_ww.warewulf_image_name(REF), "rockylinux-9.9")
        self.assertEqual(_ww.warewulf_image_name(REF.replace(":9.9@", ":10.3@")), "rockylinux-10.3")

    def test_the_source_is_by_digest_alone(self):
        self.assertEqual(
            _ww.warewulf_image_source(REF), "docker://ghcr.io/warewulf/warewulf-rockylinux@sha256:" + "a" * 64
        )

    def test_a_reference_without_tag_and_digest_is_refused(self):
        for bad in ("ghcr.io/warewulf/warewulf-rockylinux:9", "ghcr.io/x@sha256:" + "a" * 64, "", REF + " "):
            with self.subTest(ref=bad), self.assertRaises(ValueError):
                _ww.warewulf_image_source(bad)

    def test_every_pinned_image_gives_a_name_warewulf_takes(self):
        defaults = yaml.safe_load((ROOT / "roles/warewulf/defaults/main.yml").read_text())
        platforms = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
        for key, ref in defaults["warewulf_images"].items():
            with self.subTest(platform=key):
                self.assertIn(key, platforms)
                self.assertRegex(_ww.warewulf_image_name(ref), r"^[\w.:-]+$")


class Accounts(unittest.TestCase):
    """2026-12-13: the hub's own unbound took group number 985 after the image was
    imported, which the image's cockpit-wsinstance held; syncuser stopped there, the
    image kept its own numbers for unbound, and unbound on the nodes could not write its
    trust anchor (Permission denied), so slurmd, after it, never started."""

    SERVER = "root:x:0:\nunbound:x:985:\nwheel:x:10:ik\n"
    IMAGE = "root:x:0:\nwheel:x:10:\nunbound:x:970:\ncockpit-wsinstance:x:985:\nchrony:x:990:\n"

    def test_an_image_only_name_on_a_server_number(self):
        self.assertEqual(_ww.warewulf_id_squatters(self.SERVER, self.IMAGE), ["cockpit-wsinstance"])

    def test_an_image_whose_nodes_read_the_directory_keeps_no_person(self):
        # The image's copies of the server's people would come back on the nodes (the
        # merge adds the names only the image has) once the server's own were retired.
        files = {
            "passwd": "root:x:0:0::/root:/bin/bash\nalice:x:1001:1001::/home/alice:/bin/bash\n"
                      "slurm:x:202:202::/var/lib/slurm:/sbin/nologin\nnobody:x:65534:65534::/:/sbin/nologin\n",
            "group": "wheel:x:10:alice\nalice:x:1001:\nlab:x:2000:alice\nslurm:x:202:\n",
            "shadow": "root:!::\nalice:$6$s$h:1::\nslurm:!!::\n",
            "gshadow": "wheel:::alice\nalice:!::\nlab:!::alice\n",
        }  # fmt: skip
        out = _ww.warewulf_image_without_people(files, 1000, 60000)
        self.assertEqual((out["users"], out["groups"]), (["alice"], ["alice", "lab"]))
        self.assertEqual(
            out["files"]["passwd"],
            "root:x:0:0::/root:/bin/bash\n"
            "slurm:x:202:202::/var/lib/slurm:/sbin/nologin\nnobody:x:65534:65534::/:/sbin/nologin\n",
        )
        self.assertEqual(out["files"]["group"], "wheel:x:10:alice\nslurm:x:202:\n")
        self.assertEqual(out["files"]["shadow"], "root:!::\nslurm:!!::\n")
        self.assertEqual(out["files"]["gshadow"], "wheel:::alice\n")
        # Nothing in the range: every file as it was.
        kept = _ww.warewulf_image_without_people(
            {k: v for k, v in files.items() if k != "gshadow"}, 3000, 4000
        )
        self.assertEqual(kept["files"], {k: v for k, v in files.items() if k != "gshadow"})
        # A service account whose fixed number lies in the range stays (slurm's 22078).
        services = {
            "passwd": "slurm:x:22078:22078::/var/lib/slurm:/sbin/nologin\n",
            "group": "slurm:x:22078:\n",
        }
        self.assertEqual(_ww.warewulf_image_without_people(services, 1000, 60000, [22078])["files"], services)
        self.assertEqual(_ww.warewulf_image_without_people(services, 1000, 60000)["users"], ["slurm"])

    def test_a_secret_moved_to_the_overlay_gets_its_directories_below_etc(self):
        self.assertEqual(
            _ww.warewulf_parents(["/etc/sssd/conf.d/50-reader.conf", "/etc/sssd/other", "/etc/top"]),
            ["/etc/sssd", "/etc/sssd/conf.d"],
        )
        self.assertEqual(_ww.warewulf_parents([]), [])

    def test_names_both_have_are_syncusers_to_renumber(self):
        # unbound differs (970 against 985): syncuser renumbers it; chrony is the image's alone
        self.assertEqual(_ww.warewulf_id_squatters(self.SERVER, "unbound:x:970:\nchrony:x:990:\n"), [])
        self.assertEqual(_ww.warewulf_id_renumbered(self.SERVER, self.IMAGE), ["unbound"])
        self.assertEqual(_ww.warewulf_id_renumbered(self.SERVER, self.SERVER), [])

    def test_a_squatter_moves_to_the_lowest_number_neither_uses(self):
        image = self.IMAGE + "a:x:201:\n"
        self.assertEqual(_ww.warewulf_id_moves(self.SERVER, image), {"cockpit-wsinstance": [985, 202]})
        self.assertEqual(_ww.warewulf_id_moves(self.SERVER, self.SERVER), {})
        with self.assertRaises(ValueError):
            _ww.warewulf_id_moves(self.SERVER, image, 201, 201)

    def rendered(self, name, server, image):
        """What a node gets as /etc/NAME from the role's template."""
        tasks = yaml.safe_load((ROOT / "roles/warewulf/tasks/overlays.yml").read_text())
        (task,) = [t for t in tasks if t["name"] == "Give the nodes the server's accounts"]
        settings = {**role_variables("system_accounts"), "item": {"name": name}}
        with tempfile.TemporaryDirectory() as tmp:
            texts = {
                "ww": render(task["ansible.builtin.copy"]["content"], settings),
                "server": server,
                "image": image,
            }
            for file, text in texts.items():
                Path(tmp, file).write_text(text)
            return subprocess.run(["go", "run", ROOT / "tests/warewulf/account_template.go", *(f"{tmp}/{f}" for f in texts)],
                                  capture_output=True, text=True, check=True, timeout=bounds.CHILD).stdout  # fmt: skip

    @unittest.skipUnless(shutil.which("go"), "needs go")
    def test_a_shared_service_group_keeps_the_members_only_the_image_has(self):
        # 2026-12-26: a login node's user-path-check was out of cluster-metrics a minute after
        # each deploy, as the server's line has the server's accounts alone.
        server = "root:x:0:\nwheel:x:10:ann\ncluster-metrics:x:22083:slurm\nempty:x:7:\n"
        image = (
            "root:x:0:\nwheel:x:10:ann,bob\ncluster-metrics:x:22083:slurm,user-path-check\nchrony:x:990:\n"
        )
        self.assertEqual(
            self.rendered("group", server, image).splitlines(),
            [
                "root:x:0:",
                "wheel:x:10:ann",
                "cluster-metrics:x:22083:slurm,user-path-check",
                "empty:x:7:",
                "chrony:x:990:",
            ],
        )  # bob was taken out of wheel on the server
        self.assertEqual(
            self.rendered("group", image, server).splitlines()[2],
            "cluster-metrics:x:22083:slurm,user-path-check",
        )

    @unittest.skipUnless(shutil.which("go"), "needs go")
    def test_the_other_account_files_are_the_servers_then_the_images(self):
        server = "root:x:0:0::/root:/bin/bash\n"
        image = "root:x:0:0::/root:/bin/sh\nchrony:x:990:990::/:/sbin/nologin\n"
        self.assertEqual(
            self.rendered("passwd", server, image).splitlines(), [server.strip(), image.splitlines()[1]]
        )

    def test_empty_and_odd_lines(self):
        self.assertEqual(_ww.warewulf_id_squatters("", "a:x:1:\n"), [])
        self.assertEqual(_ww.warewulf_id_squatters("a:x:1:\n", "# comment\n\nb:x:1:\nc:x::\n"), ["b"])


class Network(unittest.TestCase):
    def test_the_network_of_an_address(self):
        self.assertEqual(_ww.warewulf_network("10.0.2.7", "255.255.252.0"), "10.0.0.0")
        self.assertEqual(_ww.warewulf_network("192.0.2.1", "255.255.255.0"), "192.0.2.0")


HOSTVARS = {
    "n1": {"warewulf_hwaddr": "02:00:00:00:00:01", "ansible_host": "192.0.2.11"},
    "n2": {
        "warewulf_hwaddr": "02-00-00-00-00-0A",
        "warewulf_node_ipaddr": "192.0.2.12",
        "warewulf_node_netdev": "eth1",
    },
}


class Nodes(unittest.TestCase):
    def test_each_node_from_its_host_vars(self):
        nodes = _ww.warewulf_nodes(HOSTVARS, ["n1", "n2"], "nodes")
        self.assertEqual(
            nodes["n1"],
            {
                "profiles": ["default", "nodes"],
                "network devices": {"default": {"hwaddr": "02:00:00:00:00:01", "ipaddr": "192.0.2.11"}},
            },
        )
        # Lower case and colons, as wwctl --hwaddr stores it; the device where it differs.
        self.assertEqual(
            nodes["n2"]["network devices"]["default"],
            {"hwaddr": "02:00:00:00:00:0a", "ipaddr": "192.0.2.12", "device": "eth1"},
        )
        self.assertEqual(_ww.warewulf_hosts(nodes), ["192.0.2.11 n1", "192.0.2.12 n2"])

    def test_the_boot_device_name_only_where_it_differs_from_the_profiles(self):
        hv = {
            h: {**HOSTVARS[h], "warewulf_node_netdev": HOSTVARS[h].get("warewulf_node_netdev", "eno1")}
            for h in HOSTVARS
        }
        nodes = _ww.warewulf_nodes(hv, ["n1", "n2"], "nodes", None, "eno1")
        self.assertNotIn("device", nodes["n1"]["network devices"]["default"])
        self.assertEqual(nodes["n2"]["network devices"]["default"]["device"], "eth1")

    def test_a_node_with_its_own_disks_gets_the_shared_mounts_and_its_own(self):
        shared = [{"spec": "hub:/sw", "file": "/sw", "vfstype": "nfs", "mntops": "defaults"}]
        scratch = {"spec": "LABEL=job-scratch", "file": "/var/spool/slurmd-private", "vfstype": "xfs"}
        nodes = _ww.warewulf_nodes(HOSTVARS, ["n1", "n2"], "nodes", fstab=shared, own_fstab={"n2": [scratch]})
        self.assertNotIn("resources", nodes["n1"], "a node without mounts of its own keeps the profile's")
        self.assertEqual(nodes["n2"]["resources"], {"fstab": shared + [scratch]})
        twice = {"n2": [dict(scratch, file="/sw")]}
        with self.assertRaisesRegex(ValueError, "mounted twice"):
            _ww.warewulf_nodes(HOSTVARS, ["n2"], "nodes", fstab=shared, own_fstab=twice)

    def test_no_nodes(self):
        self.assertEqual(_ww.warewulf_nodes(HOSTVARS, [], "nodes"), {})
        self.assertEqual(_ww.warewulf_hosts({}), [])

    def test_a_node_without_its_mac_or_address_is_refused(self):
        for hv in ({"ansible_host": "192.0.2.1"}, {"warewulf_hwaddr": "02:00:00:00:00:01"},
                   {"warewulf_hwaddr": "zz", "ansible_host": "192.0.2.1"}):  # fmt: skip
            with self.subTest(hostvars=hv), self.assertRaises(ValueError):
                _ww.warewulf_nodes({"n": hv}, ["n"], "nodes")

    def test_two_nodes_never_share_an_address(self):
        same_mac = {"a": dict(HOSTVARS["n1"]), "b": {**HOSTVARS["n1"], "ansible_host": "192.0.2.99"}}
        same_ip = {
            "a": dict(HOSTVARS["n1"]),
            "b": {"warewulf_hwaddr": "02:00:00:00:00:09", "ansible_host": "192.0.2.11"},
        }
        for hv in (same_mac, same_ip):
            with self.assertRaisesRegex(ValueError, "same"):
                _ww.warewulf_nodes(hv, ["a", "b"], "nodes")

    IB = {"ib": {"type": "infiniband", "device": "ibp1s0", "netmask": "255.255.255.0"}}

    def test_a_further_device_gives_each_node_only_what_differs(self):
        """IPoIB on every node: the profile has the device, its type and netmask, a node
        its address; a node's own device name wins where its hardware differs."""
        hv = {
            "n1": {**HOSTVARS["n1"], "warewulf_network_devices": {"ib": {"ipaddr": "198.51.100.1"}}},
            "n2": {
                **HOSTVARS["n2"],
                "warewulf_network_devices": {**self.IB, "ib": {**self.IB["ib"], "device": "ibs8f0", "ipaddr": "198.51.100.2"}},
            },
            "n3": {"warewulf_hwaddr": "02:00:00:00:00:03", "ansible_host": "192.0.2.13", "warewulf_network_devices": self.IB},
        }  # fmt: skip
        nodes = _ww.warewulf_nodes(hv, ["n1", "n2", "n3"], "nodes", self.IB)
        self.assertEqual(nodes["n1"]["network devices"]["ib"], {"ipaddr": "198.51.100.1"})
        self.assertEqual(nodes["n2"]["network devices"]["ib"], {"device": "ibs8f0", "ipaddr": "198.51.100.2"})
        # A node that only inherits the group's value has nothing of its own.
        self.assertEqual(list(nodes["n3"]["network devices"]), ["default"])

    def test_a_further_device_is_checked(self):
        for devices in (
            {"default": {"ipaddr": "198.51.100.1"}},
            {"ib": {"ipadr": "198.51.100.1"}},
            {"ib": "x"},
        ):
            with self.subTest(devices=devices), self.assertRaises(ValueError):
                _ww.warewulf_nodes(
                    {"n": {**HOSTVARS["n1"], "warewulf_network_devices": devices}}, ["n"], "nodes"
                )
        two = {
            h: {**HOSTVARS[h], "warewulf_network_devices": {"ib": {"ipaddr": "198.51.100.1"}}}
            for h in ("n1", "n2")
        }
        with self.assertRaisesRegex(ValueError, "same address 198.51.100.1"):
            _ww.warewulf_nodes(two, ["n1", "n2"], "nodes")


class Profile(unittest.TestCase):
    BASE = {"image": "rockylinux-9.9", "system_overlay": "sys", "runtime_overlay": "run"}

    def test_openhpcs_nodes_profile(self):
        profile = _ww.warewulf_profile_fields(
            {
                **self.BASE,
                "netdev": "eth0",
                "netmask": "255.255.255.0",
                "gateway": "192.0.2.254",
                "dns_servers": ["192.0.2.53", "192.0.2.54"],
            }  # fmt: skip
        )
        self.assertEqual(profile["image name"], "rockylinux-9.9")
        self.assertEqual(profile["system overlay"], ["sys", "localtime", "~ssh.host_keys"])
        self.assertEqual(profile["runtime overlay"], ["syncuser", "run", "ssh.host_keys"])
        self.assertEqual(
            profile["network devices"],
            {
                "default": {
                    "device": "eth0",
                    "netmask": "255.255.255.0",
                    "gateway": "192.0.2.254",
                    "tags": {"DNS1": "192.0.2.53", "DNS2": "192.0.2.54"},
                }
            },  # fmt: skip
        )
        self.assertNotIn("tags", profile)  # slurmd's options are the image's (roles/slurm)

    def test_the_images_kernel_arguments_are_the_sets_own(self):
        profile = _ww.warewulf_profile_fields(
            {**self.BASE, "kernel_args": ["console=tty0", "console=ttyS1,115200n8"]}
        )
        self.assertEqual(profile["kernel"], {"args": ["console=tty0", "console=ttyS1,115200n8"]})
        self.assertNotIn("kernel", _ww.warewulf_profile_fields({**self.BASE, "kernel_args": []}))

    def test_further_devices_are_the_profiles_beside_the_boot_one(self):
        profile = _ww.warewulf_profile_fields({**self.BASE, "netdev": "eno1", "network_devices": Nodes.IB})
        self.assertEqual(profile["network devices"], {"default": {"device": "eno1"}, **Nodes.IB})

    def test_the_boot_method_is_the_ipxe_menu_entry_tag(self):
        profile = _ww.warewulf_profile_fields({**self.BASE, "ipxe_menu_entry": "dracut"})
        self.assertEqual(profile["tags"], {"IPXEMenuEntry": "dracut"})
        profile = _ww.warewulf_profile_fields({**self.BASE, "ipxe_menu_entry": ""})
        self.assertNotIn("tags", profile)

    def test_unset_fields_are_left_out_and_the_sites_win(self):
        profile = _ww.warewulf_profile_fields(
            {**self.BASE, "extra": {"comment": "site", "ipxe template": "x"}}
        )
        self.assertNotIn("network devices", profile)
        self.assertNotIn("tags", profile)
        self.assertEqual(profile["comment"], "site")
        self.assertEqual(profile["ipxe template"], "x")


class Overlays(unittest.TestCase):
    """What the image's record claims of the overlays (tasks/image_overlay_claim.yml)."""

    def test_a_set_gets_the_default_profiles_overlays_less_the_ones_it_takes_out(self):
        default = {"system overlay": ["wwinit", "ssh.host_keys"], "runtime overlay": ["hosts"]}
        nodes = {"system overlay": ["site", "~ssh.host_keys"], "runtime overlay": ["hosts", "ssh.host_keys"]}
        self.assertEqual(
            _ww.warewulf_profile_overlays([default, nodes]), ["wwinit", "site", "hosts", "ssh.host_keys"]
        )
        self.assertEqual(_ww.warewulf_profile_overlays([default, {}]), ["wwinit", "ssh.host_keys", "hosts"])

    def test_their_files_are_named_as_the_node_has_them(self):
        script = yaml.safe_load((ROOT / "roles/warewulf/vars/main.yml").read_text())[
            "_warewulf_overlay_files"
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("dist/issue/rootfs/etc/issue.ww", "dist/both/rootfs/etc/dist", "site/both/rootfs/etc/site",
                         "site/both/rootfs/warewulf/init.d/80-x"):  # fmt: skip
                path = Path(tmp, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()

            def files(*overlays):
                return subprocess.run(["sh", "-c", script, "sh", f"{tmp}/site", f"{tmp}/dist", *overlays],
                                      capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip

            self.assertEqual(files("issue", "both").stdout.split(), ["/etc/issue", "/etc/site"])
            self.assertNotEqual(files("issue", "gone").returncode, 0)


JOBS = """
- hosts: all
  gather_facts: false
  vars: {{ansible_async_dir: "{base}/async", _warewulf_image_job_seconds: 60}}
  tasks:
    - name: leave each running
      change_command:
        argv: [sh, -c, "{{{{ item.run }}}}"]
        unless: [sh, -c, "{{{{ item.unless }}}}"]
      async: 60
      poll: 0
      register: job
      loop:
        - {{run: "sleep 2; touch {base}/first", unless: "false"}}
        - {{run: "touch {base}/needless", unless: "true"}}
        - {{run: "sleep 1; echo no space >&2; exit 3", unless: "false"}}
    - ansible.builtin.copy: {{dest: "{base}/at-once", content: "{{{{ job.results | map(attribute='ansible_job_id', default='') | list | to_json }}}}"}}
      check_mode: false
    - include_tasks: {tasks}/image_job.yml
      vars: {{_warewulf_job: "{{{{ item.ansible_job_id | default('') }}}}", _warewulf_job_name: a build}}
      loop: "{{{{ job.results }}}}"
"""


class ImageJobs(unittest.TestCase):
    """What is left running for each image (tasks/image_job.yml waits for it): a real run."""

    def play(self, *extra):
        base = local_scratch.directory("image-jobs")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(JOBS.format(base=base, tasks=ROOT / "roles/warewulf/tasks"))
        done = subprocess.run(
            ["ansible-playbook", "-i", "server,", "-c", "local", str(base / "play.yml"), *extra,
             "-e", f"ansible_python_interpreter={sys.executable}"],
            cwd=ROOT, env=unrecorded.env(), capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        return done, base

    def test_the_wait_ends_with_each_job_and_stops_at_a_failed_one(self):
        done, base = self.play()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no space", done.stdout, "why it failed is shown")
        jobs = json.loads((base / "at-once").read_text())
        self.assertEqual([bool(j) for j in jobs], [True, False, True], "what is there already runs nothing")
        self.assertTrue((base / "first").exists(), "waited for")
        self.assertFalse((base / "needless").exists())

    def test_a_preview_leaves_nothing_running(self):
        done, base = self.play("--check")
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        self.assertEqual(json.loads((base / "at-once").read_text()), ["", "", ""])
        self.assertFalse((base / "first").exists())


class ImageChroot(unittest.TestCase):
    """The roles run in an image on the server's own kernel: they cannot change it."""

    CHROOT = ROOT / "roles/warewulf/files/image-chroot"
    NET_ADMIN, SYS_BOOT, SYS_MODULE, SYS_TIME = 12, 22, 16, 25  # linux/capability.h

    def test_the_connection_and_the_exit_script_enter_through_it(self):
        role = yaml.safe_load((ROOT / "roles/warewulf/vars/main.yml").read_text())
        self.assertEqual(role["_warewulf_image_chroot"], "{{ role_path }}/files/image-chroot")
        self.assertIn("'dest': '/proc/sys', 'opts': 'bind,ro'", role["_warewulf_image_mounts"])
        for name, line in (
            ("image_open_set.yml", 'ansible_chroot_exe: "{{ _warewulf_image_chroot }}"'),
            ("image_close_set.yml", 'argv: ["{{ _warewulf_image_chroot }}",'),
        ):
            with self.subTest(file=name):
                self.assertIn(line, (ROOT / "roles/warewulf/tasks" / name).read_text())
        self.assertTrue(self.CHROOT.stat().st_mode & 0o111, "the connection plugin executes it")

    def test_the_servers_dnf_cache_leaves_before_the_exit_script_cleans(self):
        role = yaml.safe_load((ROOT / "roles/warewulf/vars/main.yml").read_text())
        self.assertIn(
            "'src': _warewulf_image_dnf_cache, 'dest': '/var/cache/dnf'", role["_warewulf_image_mounts"]
        )
        close = [
            t["name"] for t in yaml.safe_load((ROOT / "roles/warewulf/tasks/image_close_set.yml").read_text())
        ]
        self.assertLess(
            close.index("Take the server's dnf cache out of the image"),
            close.index("Run the image's exit script"),
        )

    def test_nothing_in_it_holds_a_capability_over_the_servers_kernel(self):
        # root of a user namespace of its own, the right to chroot without being root
        done = subprocess.run(
            [
                "unshare",
                "--map-root-user",
                str(self.CHROOT),
                "/",
                "sh",
                "-c",
                "grep ^CapEff /proc/self/status",
            ],
            capture_output=True,
            text=True,
        )
        if "unshare" in done.stderr:
            self.skipTest("no unprivileged user namespaces here")
        self.assertEqual(done.returncode, 0, done.stderr)
        held = int(done.stdout.split()[1], 16)
        self.assertTrue(held, "still root otherwise")
        for cap in (self.NET_ADMIN, self.SYS_BOOT, self.SYS_MODULE, self.SYS_TIME):
            with self.subTest(capability=cap):
                self.assertFalse(held >> cap & 1)


class NodeSets(unittest.TestCase):
    """Login hosts beside the compute nodes: each set its profile and its own image."""

    HV = {
        **HOSTVARS,
        "l1": {
            "warewulf_hwaddr": "02:00:00:00:00:21",
            "ansible_host": "192.0.2.21",
            "warewulf_node_set": "logins",
        },
    }

    def test_each_set_boots_its_own_image(self):
        sets = _ww.warewulf_sets(self.HV, ["n1", "l1", "n2"], "nodes", "rockylinux-9.7")
        self.assertEqual(
            sets,
            {
                "nodes": {"image": "rockylinux-9.7", "hosts": ["n1", "n2"]},
                "logins": {"image": "rockylinux-9.7-logins", "hosts": ["l1"]},
            },
        )
        # The role's own set is always there, first, if no host is in it.
        self.assertEqual(list(_ww.warewulf_sets(self.HV, ["l1"], "nodes", "img")), ["nodes", "logins"])

    def test_a_node_gets_its_sets_profile(self):
        nodes = _ww.warewulf_nodes(self.HV, ["n1", "l1"], "nodes")
        self.assertEqual(nodes["n1"]["profiles"], ["default", "nodes"])
        self.assertEqual(nodes["l1"]["profiles"], ["default", "logins"])

    def test_a_node_keeps_what_differs_from_its_own_sets_profile(self):
        """A login whose set replaces the profile's IPoIB netmask keeps a netmask equal to
        the compute nodes' one: its own profile would give it another."""
        ib = Nodes.IB
        hv = {"l1": {**self.HV["l1"], "warewulf_network_devices": ib}}
        sets = {"logins": {"network_devices": {"ib": {**ib["ib"], "netmask": "255.255.0.0"}}}}
        nodes = _ww.warewulf_nodes(hv, ["l1"], "nodes", ib, None, sets)
        self.assertEqual(nodes["l1"]["network devices"]["ib"], {"netmask": "255.255.255.0"})
        self.assertNotIn("ib", _ww.warewulf_nodes(hv, ["l1"], "nodes", ib)["l1"]["network devices"])

    def test_a_set_name_is_one_a_profile_and_an_image_can_carry(self):
        for bad in ("log ins", "-x", "a/b", "a.b"):
            with self.subTest(bad), self.assertRaises(ValueError):
                _ww.warewulf_sets({"l1": {**self.HV["l1"], "warewulf_node_set": bad}}, ["l1"], "nodes", "img")

    def test_a_sets_profile_says_which_set_it_is(self):
        profile = _ww.warewulf_profile_fields({**Profile.BASE, "set": "logins"})
        self.assertEqual(profile["comment"], "deepops: the node set logins (roles/warewulf)")
        self.assertEqual(
            _ww.warewulf_profile_fields(Profile.BASE)["comment"],
            "deepops: every node of [warewulf-node] (roles/warewulf)",
        )


# wwctl for one image: an import makes the directory, then stops there or half way through the
# files where the test says so, as a run cut short does.
WWCTL = """#!/bin/sh
echo "$*" >> {log}
root={chroots}/img/rootfs
case "$1 $2" in
"image import")
    [ ! -d {chroots}/img ] || [ "$3" = --force ] || {{ echo "image name exists" >&2; exit 1; }}
    rm -rf {chroots}/img; mkdir -p $root
    [ "$CUT" != download ] || exit 1
    mkdir $root/etc; for f in passwd group os-release; do echo root:x:0: > $root/etc/$f; done
    [ "$CUT" != unpack ] || exit 1
    touch $root/last ;;
"image build") ls $root > {built} ;;
esac
"""
BRING = """
- hosts: localhost
  connection: local
  gather_facts: false
  vars_files: [{role}/defaults/main.yml, {role}/vars/main.yml]
  tasks:
    - ansible.builtin.include_tasks: {role}/tasks/image_bring.yml
      vars:
        _warewulf_set_image_name: img
        warewulf_node_platform: rocky-9
        warewulf_chroot_dir: {chroots}
        _warewulf_image_built: {built}
        deepops_fetched: [sh, {fetched}, "60"]
"""


class ImageBrought(unittest.TestCase):
    """An image is the site's once it was imported whole, given its accounts and built; what a run
    cut short left is imported again (tasks/image_bring.yml, run with a wwctl of the test's)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.names = {n: self.dir / n for n in ("chroots", "log", "built")}
        self.names["chroots"].mkdir()
        (self.dir / "bin").mkdir()
        for name, body in {
            "wwctl": WWCTL.format(**self.names),
            "chroot": "#!/bin/sh\n",
            "sleep": "#!/bin/sh\n",
        }.items():
            (self.dir / "bin" / name).write_text(body)
            (self.dir / "bin" / name).chmod(0o755)
        (self.dir / "play.yml").write_text(
            BRING.format(
                role=ROOT / "roles/warewulf", fetched=ROOT / "plugins/packages/fetched.sh", **self.names
            )
        )

    def bring(self, cut=""):
        """(exit status, what wwctl was asked for) of one run."""
        self.names["log"].write_text("")
        env = unrecorded.env(
            PATH=f"{self.dir / 'bin'}:{os.environ['PATH']}",
            CUT=cut,
            ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
        )
        done = subprocess.run([str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", str(self.dir / "play.yml")], cwd=ROOT,
                              env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT)  # fmt: skip
        self.said = done.stdout + done.stderr
        return done.returncode, [" ".join(x.split()[:2]) for x in self.names["log"].read_text().splitlines()]

    def test_what_a_cut_import_left_is_imported_again(self):
        for cut in ("download", "unpack"):
            with self.subTest(cut=cut):
                self.assertNotEqual(self.bring(cut)[0], 0)
                self.assertFalse(self.names["built"].exists(), "nothing for a node to boot")
                rc, asked = self.bring()
                self.assertEqual(
                    (rc, asked), (0, ["image import", "image syncuser", "image build"]), self.said
                )
                self.assertEqual(self.names["built"].read_text().split(), ["etc", "last"], "the whole system")
                self.assertEqual(self.bring(), (0, []), "the site's from then on")
                self.names["built"].unlink()
                shutil.rmtree(self.names["chroots"] / "img")

    def test_a_directory_another_program_made_is_no_image(self):
        (self.names["chroots"] / "img/rootfs/var/lib/rpm").mkdir(parents=True)
        self.assertEqual(self.bring(), (0, ["image import", "image syncuser", "image build"]), self.said)

    def test_the_sites_image_is_never_imported_again(self):
        etc = self.names["chroots"] / "img/rootfs/etc"
        etc.mkdir(parents=True)
        for name in ("passwd", "group", "os-release"):
            (etc / name).write_text("root:x:0:\n")
        self.assertEqual(self.bring(), (0, ["image syncuser", "image build"]), "it lacks its build alone")

    def test_the_registry_names_an_image_once_it_is_there(self):
        tasks = yaml.safe_load((ROOT / "roles/warewulf/tasks/present.yml").read_text())
        (block,) = [t["block"] for t in tasks if t["name"] == "Configure Warewulf"]
        order = [t.get("ansible.builtin.include_tasks") for t in block]
        self.assertLess(order.index("image.yml"), order.index("nodes_conf.yml"))


class HostsFile(unittest.TestCase):
    """A node's /etc/hosts has one writer: the overlay, which brings the server's (2026-12-27: each
    hosts.yml wrote it without the server's fragments, and each overlay build put them back)."""

    def test_the_deploy_writes_it_on_no_node_warewulf_boots(self):
        (play,) = yaml.safe_load((ROOT / "playbooks/generic/hosts.yml").read_text())
        (task,) = [t for t in play["tasks"] if t["name"] == "Set /etc/hosts"]
        paths = yaml.safe_load((ROOT / "roles/deepops_paths/defaults/main.yml").read_text())
        groups = {"warewulf-node": ["n1"], "all": ["n1", "server", "image"]}
        for host, connection, written in (
            ("server", "ssh", True),
            ("n1", "ssh", False),
            ("image", "chroot", False),
        ):
            known = {**paths, "groups": groups, "inventory_hostname": host, "ansible_connection": connection}
            self.assertEqual(condition(task["when"], known), written, host)

    def test_the_overlays_follow_it(self):
        variables = yaml.safe_load((ROOT / "roles/warewulf/vars/main.yml").read_text())
        self.assertIn("/etc/hosts", variables["_warewulf_given_files"])
        for unit in variables["_warewulf_rebuild_unit_files"]:
            self.assertIn("_warewulf_given_files", unit["content"], unit["name"])


class ImageClose(unittest.TestCase):
    """The close of the node images (tasks/image_close.yml) after the roles ran in them."""

    TASKS = ROOT / "roles/warewulf/tasks"

    def test_a_stopped_close_still_builds_the_overlays(self):
        # A step that stops the close leaves the overlays built for the images closed
        # before it, whose secrets moved out of them into the runtime overlay: their nodes
        # booted the stale overlay, without the directory's password, and sssd stayed
        # offline.
        tasks = yaml.safe_load((self.TASKS / "image_close.yml").read_text())
        close = next(t for t in tasks if "block" in t)
        for step in ("image_close_set.yml", "nodes_conf.yml"):
            self.assertIn(step, str(close["block"]))
        builds = [
            t
            for t in close["rescue"]
            if t.get("change_command", {}).get("argv") == ["wwctl", "overlay", "build"]
        ]
        self.assertEqual(len(builds), 1)
        self.assertIn("ansible.builtin.fail", close["rescue"][-1])  # and the run still stops

    def test_what_runs_beside_the_other_image_is_waited_for(self):
        """Each image's initramfs is made before its mounts go, and no image counts as
        built, nor do the services restart, before its build ended."""
        steps = {n: yaml.safe_load((self.TASKS / f"{n}.yml").read_text())
                 for n in ("image_boot", "image_close_set", "image_close")}  # fmt: skip
        left = {n: [i for i, t in enumerate(v) if t.get("poll") == 0] for n, v in steps.items()}
        self.assertEqual({n: len(v) for n, v in left.items()},
                         {"image_boot": 1, "image_close_set": 1, "image_close": 0})  # fmt: skip
        for name, (at, *_) in ((n, v) for n, v in left.items() if v):
            noted = steps[name][at + 1]["ansible.builtin.set_fact"]
            self.assertIn(steps[name][at]["register"], str(noted), "its job is kept for the wait")

        def includes(tasks):
            return [t.get("ansible.builtin.include_tasks") for t in tasks]

        close = includes(steps["image_close_set"])
        umount = next(
            i for i, t in enumerate(steps["image_close_set"]) if "umount" in str(t.get("change_command"))
        )
        self.assertLess(close.index("image_job.yml"), umount)
        block = next(t for t in steps["image_close"] if "block" in t)["block"]
        self.assertEqual(
            includes(block)[:3], ["image_boot.yml", "image_close_set.yml", "image_job.yml"], "before all else"
        )

    def test_the_close_reads_no_fact_only_the_server_deploy_sets(self):
        # The close shares task files with the server's deploy (tasks/present.yml): a fact
        # set there alone is undefined in an image run (the node registry's nodes, the
        # first run to reach the close's end, 2026-12-16). Such a value goes in the role's
        # vars, which both read.
        def walk(items):
            for t in items or []:
                if isinstance(t, dict):
                    yield t
                    for key in ("block", "rescue", "always"):
                        yield from walk(t.get(key))

        def sets(path):
            names = set()
            for t in walk(yaml.safe_load(path.read_text())):
                facts = t.get("ansible.builtin.set_fact") or t.get("set_fact")
                names |= set(facts) if isinstance(facts, dict) else set()
                names |= {t["register"]} if "register" in t else set()
            return names

        close, todo = set(), ["image_close.yml"]
        while todo:
            name = todo.pop()
            if name not in close:
                close.add(name)
                todo += re.findall(r"include_tasks: (\S+\.yml)", (self.TASKS / name).read_text())
        ours = set().union(*(sets(self.TASKS / f) for f in close | {"image_open.yml", "image_open_set.yml"}))
        elsewhere = set().union(*(sets(p) for p in self.TASKS.glob("*.yml") if p.name not in close)) - ours
        templates = ROOT / "roles/warewulf/templates"
        read = " ".join((self.TASKS / f).read_text() for f in close) + " ".join(
            (templates / t).read_text()
            for f in close
            for t in re.findall(r"src: (\S+\.j2)", (self.TASKS / f).read_text())
            if (templates / t).is_file()
        )
        self.assertEqual(sorted(n for n in elsewhere if re.search(rf"\b{re.escape(n)}\b", read)), [])


class Renumbered(unittest.TestCase):
    """What a renumbered account changes beside its files' owners (2026-12-26)."""

    def modes(self, action, rows):
        """The package modes script's status, its rpm answering ROWS ({path: mode})."""
        with tempfile.TemporaryDirectory() as tmp:
            rpm = Path(tmp, "rpm")
            rpm.write_text("#!/bin/sh\ncat <<'E'\n" + "".join(f"{m} {p}\n" for p, m in rows.items()) + "E\n")
            rpm.chmod(0o755)
            script = role_variables("warewulf")["_warewulf_package_modes"]
            return subprocess.run(["sh", "-c", script, "sh", action], timeout=bounds.CHILD,
                                  env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}).returncode  # fmt: skip

    def test_a_program_gets_back_the_setuid_bit_its_new_owner_took(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {n: Path(tmp, n) for n in ("krb5 child", "screen", "site's", "plain", "link")}
            for name, mode in (("krb5 child", 0o750), ("screen", 0o755), ("site's", 0o700), ("plain", 0o644)):
                paths[name].touch()
                paths[name].chmod(mode)
            paths["link"].symlink_to("gone")
            rows = {paths["krb5 child"]: "104750", paths["screen"]: "102755", paths["site's"]: "104755",
                    paths["plain"]: "100644", paths["link"]: "104755", Path(tmp): "040755"}  # fmt: skip
            self.assertEqual(self.modes("check", rows), 1)
            self.assertEqual(paths["screen"].stat().st_mode & 0o7777, 0o755, "a check changes nothing")
            self.assertEqual(self.modes("set", rows), 0)
            have = {n: p.stat().st_mode & 0o7777 for n, p in paths.items() if n != "link"}
            self.assertEqual(have, {"krb5 child": 0o4750, "screen": 0o2755, "site's": 0o700, "plain": 0o644})
            self.assertEqual(self.modes("check", rows), 0)

    def test_the_bits_come_back_after_the_last_new_owner(self):
        close = yaml.safe_load((ROOT / "roles/warewulf/tasks/image_accounts.yml").read_text())
        at = [i for i, t in enumerate(close) if "_warewulf_package_modes" in str(t)]
        owners = [
            i for i, t in enumerate(close) if re.search("chgrp|chown|syncuser", str(t.get("change_command")))
        ]
        self.assertEqual((len(at), len(owners)), (1, 3))
        self.assertGreater(at[0], max(owners))

    def test_an_images_own_new_account_builds_the_overlays_again(self):
        # The overlays hold the names only the image has: built before the image gained one,
        # they gave its nodes a passwd without it.
        values = {**role_variables("warewulf"), "groups": {"warewulf-node": ["n1", "l1"]},
                  "hostvars": NodeSets.HV, "warewulf_image_name": "img"}  # fmt: skip
        tasks = yaml.safe_load((ROOT / "roles/warewulf/tasks/services.yml").read_text())
        (task,) = [t for t in tasks if t["name"] == "Read the settings"]
        self.assertEqual(
            render(task["loop"], values),
            ["/etc/warewulf/warewulf.conf", "/etc/warewulf/nodes.conf", "/etc/hosts"]
            + [f"/var/lib/warewulf/chroots/{image}/rootfs/etc/{name}"
               for image in ("img", "img-logins") for name in ("passwd", "group", "shadow", "gshadow")],
        )  # fmt: skip


class PackageDocs(unittest.TestCase):
    """The image's packages get the documentation the project's image leaves out: those that
    lack a documentation file of no language, at the version installed, where it is still
    published. A repository that cannot be read fails the run; it is not "nothing to do"."""

    ROWS = [
        "slurm-26.05-1.x86_64 2 d||",  # a man page left out
        "slurm-26.05-1.x86_64 0 ||",
        "glibc-2.34-1.x86_64 2 |de|",  # another language's catalogue: install_langs
        "vim-9-1.x86_64 2 d|fr|",  # a translated man page: the same
        "bash-5-1.x86_64 0 d||",  # there
        "old-1-1.x86_64 2 d||",  # its version is no longer published
    ]

    def run_script(self, action, dnf):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "rows").write_text("\n".join(self.ROWS) + "\n")
            for name, body in {"rpm": f"cat {tmp}/rows", "dnf": dnf.format(log=tmp / "log")}.items():
                (tmp / name).write_text(f"#!/bin/sh\n{body}\n")
                (tmp / name).chmod(0o755)
            script = yaml.safe_load((ROOT / "roles/warewulf/vars/main.yml").read_text())[
                "_warewulf_package_docs"
            ]
            # Its reinstall is bounded, as in a deploy (roles/deepops_paths).
            bounded = ["sh", "-c", (ROOT / "plugins/packages/bounded.sh").read_text(), "bounded", "60"]
            script = re.sub(r"\{\{ deepops_package_bounded .*? \}\}", lambda _: shlex.join(bounded), script)
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
            rc = subprocess.run(["sh", "-c", script, "sh", action], env=env, capture_output=True).returncode
            log = tmp / "log"
            return rc, log.read_text().splitlines() if log.exists() else []

    DNF = 'echo "$@" >> {log}\ncase "$*" in *repoquery*) echo slurm-26.05-1.x86_64;; esac'

    def test_only_what_is_missing_and_published_is_installed_again(self):
        rc, log = self.run_script("set", self.DNF)
        self.assertEqual(rc, 0)
        self.assertTrue(log[0].endswith("old-1-1.x86_64 slurm-26.05-1.x86_64"), log)
        self.assertTrue(log[1].endswith("reinstall slurm-26.05-1.x86_64 --downloadonly"), log)
        self.assertTrue(log[2].endswith("reinstall slurm-26.05-1.x86_64 -C"), log)

    def test_a_check_installs_nothing(self):
        rc, log = self.run_script("check", self.DNF)
        self.assertEqual((rc, len(log)), (1, 1))
        self.assertEqual(self.run_script("check", 'echo "$@" >> {log}')[0], 0, "nothing published")

    def test_an_unreadable_repository_is_a_failure(self):
        self.assertEqual(self.run_script("set", "exit 1")[0], 1)


if __name__ == "__main__":
    unittest.main()
