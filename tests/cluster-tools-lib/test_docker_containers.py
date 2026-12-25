"""cluster_tools.docker_containers and host_evidence's minute: the containers a dockerd
holds that deepops did not start, whose each is, and a person's stopped on a computing
node once it has run a minute. A fake dockerd answers on a unix socket."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import config  # noqa: E402
from cluster_tools import docker_containers as dc  # noqa: E402
from cluster_tools import host_evidence as he  # noqa: E402
from cluster_tools import prom  # noqa: E402

LABEL = "deepops.unit"
MINUTE = 60


class FakeDockerd:
    """A unix socket that answers GET /containers/json?all=1 with CONTAINERS, as dockerd."""

    def __init__(self, path, containers, status=200):
        import socketserver
        import threading
        from http.server import BaseHTTPRequestHandler

        body = json.dumps(containers).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.server.paths.append(self.path)
                self.send_response(204)
                self.end_headers()

            def do_DELETE(self):
                self.server.paths.append(f"DELETE {self.path}")
                self.send_response(204)
                self.end_headers()

            def do_GET(self):
                self.server.paths.append(self.path)
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        class Server(socketserver.UnixStreamServer):
            def get_request(self):
                request, _ = super().get_request()
                return request, ("local", 0)

        self.server = Server(str(path), Handler)
        self.server.paths = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Containers(unittest.TestCase):
    """Containers deepops did not start are counted; where the rule is on enforce, a
    person's that has run past the minute is stopped, and nothing else is."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = time.time()
        self.containers = [
            {"State": "running", "Created": self.now - 30 * MINUTE, "Labels": {LABEL: "docker.node-exporter.service"}},
            {"State": "running", "Created": self.now - 30 * MINUTE, "Labels": {"maintainer": "x"}},
            {"State": "running", "Created": self.now - 10, "Labels": None},
            {"State": "exited", "Created": self.now - 120 * MINUTE, "Labels": {}},
        ]  # fmt: skip

    def test_the_label_marks_deepops_and_age_marks_the_past(self):
        got = dc.counted(self.containers, LABEL, self.now - MINUTE, {})
        self.assertEqual(got[("running", False, "")], 2)
        self.assertEqual(got[("running", True, "")], 1)
        self.assertEqual(got[("stopped", False, "")], 1)
        self.assertEqual(got[("stopped", True, "")], 1)

    def test_the_owner_is_the_one_person_whose_home_holds_the_bind_mounts(self):
        """Docker records no creator: the person told is the one whose home the container
        was given (the one who can stop it is told, not the
        administrators). Nobody's home, or two people's, names no one."""
        homes = {"/home/user1": "user1", "/home/user2": "user2"}

        def mounts(*sources, kind="bind"):
            return {"Mounts": [{"Type": kind, "Source": s} for s in sources]}

        self.assertEqual(dc.owner(mounts("/home/user1/data", "/home/user1"), homes), "user1")
        self.assertEqual(dc.owner(mounts("/home/user1/a", "/etc/localtime"), homes), "user1")
        self.assertEqual(dc.owner(mounts("/home/user1/a", "/home/user2/b"), homes), "")
        self.assertEqual(dc.owner(mounts("/home/user10/a"), homes), "", "a prefix of a name is no home")
        self.assertEqual(dc.owner(mounts("/home/user1/a", kind="volume"), homes), "")
        self.assertEqual(dc.owner({}, homes), "")

    def test_each_owners_containers_are_counted_and_the_unowned_keep_their_zero(self):
        mine = {"State": "running", "Created": self.now - 30 * MINUTE, "Labels": {},
                "Mounts": [{"Type": "bind", "Source": "/home/user1/work"}]}  # fmt: skip
        got = dc.counted([mine], LABEL, self.now - MINUTE, {"/home/user1": "user1"})
        self.assertEqual(got[("running", True, "user1")], 1)
        self.assertEqual(got[("running", True, "")], 0)

    def test_the_engine_api_is_read_over_dockerds_socket(self):
        sock = Path(self.tmp.name, "docker.sock")
        dockerd = FakeDockerd(sock, self.containers)
        self.addCleanup(dockerd.close)
        self.assertEqual(dc.listed(str(sock)), self.containers)
        self.assertEqual(dockerd.server.paths, ["/containers/json?all=1"])
        self.assertIsNone(dc.listed(str(Path(self.tmp.name, "missing.sock"))), "no dockerd: nothing to count")

    def test_a_persons_container_past_the_minute_is_removed_and_no_other(self):
        """Stopped, then removed as `docker rm` without -v (no v=1 in
        the request: its volumes stay)."""
        old, home = self.now - 5 * MINUTE, [{"Type": "bind", "Source": "/home/user1/work"}]
        boss = [{"Type": "bind", "Source": "/home/boss/x"}]
        rows = [{"Id": "a1", "Names": ["/web"], "State": "running", "Created": old, "Mounts": home},
                {"Id": "a2", "Names": ["/new"], "State": "running", "Created": self.now - 10, "Mounts": home},
                {"Id": "a3", "Names": ["/ours"], "State": "running", "Created": old, "Mounts": home,
                 "Labels": {LABEL: "x"}},
                {"Id": "a4", "Names": ["/whose"], "State": "running", "Created": old, "Mounts": []},
                {"Id": "a5", "Names": ["/off"], "State": "exited", "Created": old, "Mounts": home},
                {"Id": "a6", "Names": ["/admins"], "State": "running", "Created": old, "Mounts": boss}]  # fmt: skip
        sock = Path(self.tmp.name, "docker.sock")
        dockerd = FakeDockerd(sock, rows)
        self.addCleanup(dockerd.close)
        homes = {"/home/user1": "user1", "/home/boss": "boss"}
        both = [{"user": "user1", "process": "web"}, {"user": "boss", "process": "admins"}]
        for mode, removed in (("report", []), ("enforce", both)):  # no person is exempt
            with self.subTest(mode=mode):
                dockerd.server.paths.clear()
                said = []
                after, got = dc.remove_outside(
                    mode, str(sock), LABEL, rows, self.now - MINUTE, homes, said.append
                )
                self.assertEqual(
                    sorted(got, key=lambda r: r["user"]), sorted(removed, key=lambda r: r["user"])
                )
                gone = [
                    r for i in ("a1", "a6") for r in (f"/containers/{i}/stop?t=10", f"DELETE /containers/{i}")
                ]
                self.assertEqual(sorted(dockerd.server.paths), sorted(gone) if removed else [])
                self.assertEqual("a1" in [c["Id"] for c in after], not removed)
                self.assertEqual(sorted(said), [f"container-outside-slurm: container {n} of {u}: ended"
                                                for u, n in (("boss", "admins"), ("user1", "web"))] if removed else [])  # fmt: skip


class EveryMinute(unittest.TestCase):
    """host_evidence counts them every minute and, on enforce, removes a person's (roles/
    host_evidence: cluster_remove_containers on a computing node, report elsewhere)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sock = Path(self.tmp.name, "docker.sock")
        self.now = time.time()

    def cfg(self, mode="enforce", socket=None):
        docker = {"socket": str(socket or self.sock), "label": LABEL, "mode": mode}
        return {"docker": docker, "people_uids": [1000, 60000]}

    def test_a_persons_container_is_removed_and_said_for_an_hour(self):
        rows = [{"Id": "b1", "Names": ["/nb"], "State": "running", "Created": self.now - 2 * MINUTE,
                 "Mounts": [{"Type": "bind", "Source": "/home/kim/x"}]}]  # fmt: skip
        dockerd = FakeDockerd(self.sock, rows)
        self.addCleanup(dockerd.close)
        with mock.patch.object(dc, "homes", return_value={"/home/kim": "kim"}):
            values = he.containers_outside(self.cfg(), {}, self.now, log=lambda line: None)
        self.assertNotIn(prom.key("host_evidence_docker_unmanaged", state="stopped", user="kim"), values)
        self.assertEqual(values[prom.key("host_evidence_docker_unmanaged", state="running", user="")], 0)
        self.assertEqual(
            values[
                prom.key(
                    "rule_ended_timestamp_seconds", rule="container-outside-slurm", user="kim", process="nb"
                )
            ],
            int(self.now),
        )
        self.assertEqual(
            dockerd.server.paths,
            ["/containers/json?all=1", "/containers/b1/stop?t=10", "DELETE /containers/b1"],
        )

    def test_a_persons_container_that_holds_a_gpu_goes_by_the_gpu_rule(self):
        """Where people log in containers are allowed, but no GPU in no job. dockerd runs
        a container's processes as root, so the process says nobody: the container does."""
        ids = {"mine": "a" * 64, "nobodys": "b" * 64, "idle": "c" * 64}
        home = str(Path(self.tmp.name, "home"))
        containers = [
            {"Id": ids[name], "Names": [f"/{name}"], "State": "running", "Created": self.now - 600, "Labels": {},
             "Mounts": [{"Type": "bind", "Source": source}]}
            for name, source in (("mine", home), ("nobodys", "/srv"), ("idle", home))
        ]  # fmt: skip
        dockerd = FakeDockerd(Path(self.tmp.name, "gpu.sock"), containers)
        self.addCleanup(dockerd.close)
        proc = Path(self.tmp.name, "gpu-proc")
        for pid, cgroup in ((10, f"/system.slice/docker-{ids['mine']}.scope"), (11, f"/docker/{ids['nobodys']}"),
                            (12, "/user.slice/user-1.slice/session-1.scope")):  # fmt: skip
            (proc / str(pid)).mkdir(parents=True)
            (proc / str(pid) / "cgroup").write_text(f"0::{cgroup}\n")
        found = [
            {"device": f"nvidia{pid}", "pid": pid, "uid": 0, "process": "python", "bytes": 1}
            for pid in (10, 11, 12)
        ]
        cfg = {"proc_root": str(proc), "people_uids": [1, 60000], "gpu_outside_mode": "enforce",
               "docker": {"socket": str(Path(self.tmp.name, "gpu.sock")), "label": LABEL, "mode": "report"}}  # fmt: skip
        with mock.patch.object(dc, "homes", lambda *a: {home: "user1"}):
            told = he.end_gpu_containers(
                {**cfg, "gpu_outside_mode": "report"}, found, self.now, log=lambda s: None
            )
            self.assertEqual(told, ([], found), "report: nothing is touched")
            ended, left = he.end_gpu_containers(cfg, found, self.now, log=lambda s: None)
        self.assertEqual(ended, [{"device": "nvidia10", "user": "user1", "process": "python"}])
        self.assertEqual([r["pid"] for r in left], [11, 12])
        self.assertEqual([p for p in dockerd.server.paths if "json" not in p],
                         [f"/containers/{ids['mine']}/stop?t={dc.STOP_GRACE}", f"DELETE /containers/{ids['mine']}"])  # fmt: skip

    def test_no_dockerd_or_one_that_fails_says_nothing_and_fails_nothing(self):
        self.assertEqual(
            he.containers_outside(self.cfg(socket=Path(self.tmp.name, "none.sock")), {}, self.now), {}
        )
        dockerd = FakeDockerd(self.sock, {"message": "no"}, status=500)
        self.addCleanup(dockerd.close)
        with mock.patch("sys.stderr"):
            self.assertEqual(he.containers_outside(self.cfg(), {}, self.now), {})

    def test_the_config_names_the_socket_the_label_and_the_mode(self):
        path = Path(self.tmp.name, "he.json")
        base = {"proc_root": "/proc", "cgroup_root": "/sys/fs/cgroup", "textfile": "/x.prom",
                "nvidia_smi": "nvidia-smi", "systemctl": "systemctl", "people_uids": [1000, 60000]}  # fmt: skip
        path.write_text(
            json.dumps(dict(base, docker={"socket": "/run/docker.sock", "label": LABEL, "mode": "report"}))
        )
        self.assertEqual(he.load_config(str(path))["docker"]["mode"], "report")
        for wrong in ({"socket": "/run/docker.sock", "label": LABEL}, {"socket": 1, "label": LABEL, "mode": "report"},
                      {"socket": "/run/docker.sock", "label": LABEL, "mode": "maybe"}):  # fmt: skip
            path.write_text(json.dumps(dict(base, docker=wrong)))
            with self.assertRaises(config.ConfigError, msg=str(wrong)):
                he.load_config(str(path))


if __name__ == "__main__":
    unittest.main()
