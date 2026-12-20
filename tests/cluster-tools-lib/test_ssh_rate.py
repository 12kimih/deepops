"""cluster_tools.ssh_rate: the one decision on a new SSH login (roles/ssh_rate). The PAM
side, in a container: tests/ssh-rate/test_pam.py."""

import os
import pwd
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "roles/cluster_tools_lib/files"))
from cluster_tools import prom, ssh_rate  # noqa: E402

NOW = 1_800_000_000
CFG = {"mode": "refuse", "window_minutes": 10, "warn_fraction": 0.6, "refuse_sessions": 5, "block_minutes": 10,
       "block_max_minutes": 60, "exempt_users": ["boss"], "state_dir": "", "textfile": "", "docs_url": "https://d/"}  # fmt: skip


def opened(n, at=NOW, step=1.0):
    return {"sessions": [at - n * step + i * step for i in range(n)]}


class Decide(unittest.TestCase):
    def test_below_the_refuse_level_a_login_goes_through(self):
        allowed, data = ssh_rate.decide(opened(4), CFG, NOW)
        self.assertTrue(allowed)
        self.assertEqual(data["blocked_until"], 0)

    def test_at_the_refuse_level_a_block_starts(self):
        allowed, data = ssh_rate.decide(opened(5), CFG, NOW)
        self.assertFalse(allowed)
        self.assertEqual((data["block_start"], data["blocked_until"]), (NOW, NOW + 600))

    def test_sessions_out_of_the_window_do_not_count(self):
        self.assertTrue(ssh_rate.decide(opened(50, at=NOW - 601), CFG, NOW)[0])

    def test_a_person_who_stops_is_free_when_the_block_ends(self):
        _, data = ssh_rate.decide(opened(5), CFG, NOW)
        self.assertFalse(ssh_rate.decide(data, CFG, NOW + 60)[0], "still blocked")
        _, data = ssh_rate.decide(data, CFG, NOW + 60)
        allowed, data = ssh_rate.decide(data, CFG, NOW + 601)
        self.assertTrue(allowed, "the block ended and the old sessions left the window")

    def test_a_person_who_stops_is_free_when_a_block_shorter_than_the_window_ends(self):
        """block_minutes below window_minutes: the sessions that started the block are
        still in the window when it ends; counted again, the first login after it
        started another block for someone who had stopped."""
        cfg = {**CFG, "window_minutes": 30, "block_minutes": 10}
        _, data = ssh_rate.decide(opened(5), cfg, NOW)
        allowed, data = ssh_rate.decide(data, cfg, NOW + 601)
        self.assertTrue(allowed, "only the sessions since the block started count")
        data["sessions"].append(NOW + 601)
        for i in range(2, 6):
            allowed, data = ssh_rate.decide(data, cfg, NOW + 600 + i)
            self.assertTrue(allowed)
            data["sessions"].append(NOW + 600 + i)
        allowed, data = ssh_rate.decide(data, cfg, NOW + 610)
        self.assertFalse(allowed, "five new ones after it: a block again")
        self.assertEqual(data["block_start"], NOW + 610)

    def test_a_loop_while_blocked_extends_the_block_up_to_the_cap(self):
        allowed, data = ssh_rate.decide(opened(5), CFG, NOW)
        t = NOW
        for _ in range(200):  # a client retrying every 10 s for over half an hour
            t += 10
            allowed, data = ssh_rate.decide(data, CFG, t)
            self.assertFalse(allowed)
        self.assertGreater(data["blocked_until"], NOW + 600, "extended")
        self.assertLessEqual(data["blocked_until"], NOW + 3600, "never past block_max_minutes")
        for _ in range(2000):
            t += 10
            if t >= data["blocked_until"]:
                break
            _, data = ssh_rate.decide(data, CFG, t)
        self.assertEqual(data["blocked_until"], NOW + 3600, "capped")

    def test_a_repeat_block_lasts_factor_times_the_last_up_to_the_cap(self):
        """A client that reconnects as fast as it may once a block ends: each block within
        repeat_hours of the last one's end lasts block_factor times as long, up to
        block_max_minutes (2026-12-20: 100 blocks a day of 10 minutes taught one nothing)."""
        cfg = {**CFG, "block_factor": 2, "repeat_hours": 24, "block_max_minutes": 1440}
        data, t, lengths = opened(5), NOW, []
        for _ in range(9):
            allowed, data = ssh_rate.decide(data, cfg, t)
            self.assertFalse(allowed)
            lengths.append(round((data["blocked_until"] - data["block_start"]) / 60))
            t = data["blocked_until"] + 1  # free again: five new sessions at once
            data["sessions"] = [t + i for i in range(5)]
            t += 5
        self.assertEqual(lengths, [10, 20, 40, 80, 160, 320, 640, 1280, 1440])

    def test_a_block_long_after_the_last_is_a_first_again(self):
        cfg = {**CFG, "block_factor": 2, "repeat_hours": 24, "block_max_minutes": 1440}
        _, data = ssh_rate.decide(opened(5), cfg, NOW)
        later = data["blocked_until"] + 24 * 3600 + 1
        data["sessions"] = [later - 5 + i for i in range(5)]
        _, data = ssh_rate.decide(data, cfg, later)
        self.assertEqual((data["repeats"], data["blocked_until"] - later), (0, 600))

    def test_a_config_before_growth_grows_no_block(self):
        """Written before block_factor and repeat_hours (the code is deployed first)."""
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in d.iterdir()] and d.rmdir())
        path = d / "c.json"
        path.write_text(__import__("json").dumps(CFG))
        cfg = ssh_rate.load_config(str(path))
        self.assertEqual(ssh_rate.growth(cfg), (1, 0))
        data = opened(5)
        for _ in range(3):
            _, data = ssh_rate.decide(data, cfg, data["sessions"][-1] + 1)
            self.assertEqual(data["blocked_until"] - data["block_start"], 600)
            data["sessions"] = [data["blocked_until"] + 1 + i for i in range(5)]
        self.assertEqual(ssh_rate.repeat_text(cfg, 3), "")

    def test_the_refusal_says_which_repeat_and_how_long_the_next(self):
        cfg = {**CFG, "block_factor": 2, "repeat_hours": 24, "block_max_minutes": 1440}
        self.assertEqual(ssh_rate.repeat_text(cfg, 0), "반복 차단: 최근 24시간 안에 1번째 (다음 차단 20분)")
        self.assertEqual(
            ssh_rate.repeat_text(cfg, 6),
            "반복 차단: 최근 24시간 안에 7번째 (다음 차단 21시간 20분)",
        )
        self.assertIn("24시간", ssh_rate.repeat_text(cfg, 30), "the cap")

    def test_the_message_names_the_count_the_time_and_controlmaster(self):
        _, data = ssh_rate.decide(opened(5), CFG, NOW)
        text = ssh_rate.message(data, CFG, NOW)
        self.assertTrue(text.startswith(ssh_rate.REFUSED))
        for part in (
            "최근 10분 새 접속 5번 (차단 기준 5번)",
            "차단: 17:10까지",
            "https://d/",
        ):
            self.assertIn(part, text)


class Pam(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        # Read as the gate reads its file: the warn level worked out from the fraction.
        path = Path(self.dir.name) / "ssh-rate.json"
        path.write_text(__import__("json").dumps({**CFG, "state_dir": os.path.join(self.dir.name, "state"),
                                                  "textfile": os.path.join(self.dir.name, "ssh-rate.prom")}))  # fmt: skip
        self.cfg = ssh_rate.load_config(path)
        person = pwd.struct_passwd(("kim", "x", 5000, 5000, "", "/home/kim", "/bin/bash"))
        service = pwd.struct_passwd(("svc", "x", 120, 120, "", "/", "/bin/false"))
        accounts = {"kim": person, "svc": service, "boss": person}
        patch = mock.patch.object(ssh_rate.pwd, "getpwnam", side_effect=lambda n: accounts[n])
        patch.start()
        self.addCleanup(patch.stop)

    def login(self, who, now=NOW):
        status = ssh_rate.account(self.cfg, who, now)
        if status == 0:
            ssh_rate.session(self.cfg, who, now)
        return status

    def test_a_person_past_the_level_is_refused_and_the_others_are_not(self):
        self.assertEqual([self.login("kim", NOW + i) for i in range(6)], [0] * 5 + [ssh_rate.REFUSE])
        for who in ("svc", "boss"):
            with self.subTest(exempt=who):
                self.assertEqual({self.login(who, NOW + i) for i in range(20)}, {0})

    def test_warn_mode_counts_and_never_refuses(self):
        self.cfg["mode"] = "warn"
        self.assertEqual({self.login("kim", NOW + i) for i in range(20)}, {0})
        ssh_rate.metrics(self.cfg, NOW + 30)
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        self.assertEqual(values[prom.key("ssh_rate_new_sessions", user="kim")], "20", "still counted")

    def test_only_sshd_is_counted_or_refused(self):
        config = Path(self.dir.name, "c.json")
        config.write_text(__import__("json").dumps(self.cfg))
        for _ in range(10):
            self.login("kim")
        with mock.patch.dict(os.environ, {"PAM_SERVICE": "sudo", "PAM_USER": "kim"}):
            self.assertEqual(ssh_rate.main([str(config), "account"]), 0)
        with mock.patch.dict(os.environ, {"PAM_SERVICE": "sshd", "PAM_USER": "kim"}):
            self.assertEqual(ssh_rate.main([str(config), "account"]), ssh_rate.REFUSE)

    def test_the_metrics_carry_the_count_and_the_block_and_nothing_else(self):
        for i in range(6):
            self.login("kim", NOW + i)
        self.login("svc", NOW)
        ssh_rate.metrics(self.cfg, NOW + 10)
        values = prom.parse(Path(self.cfg["textfile"]).read_text())
        mine = {name: dict(labels) for (name, labels) in values if dict(labels).get("user") == "kim"}
        self.assertEqual(set(mine), {"ssh_rate_new_sessions", "ssh_rate_blocked_until_seconds",
                                     "ssh_rate_block_start_seconds", "ssh_rate_block_repeats"})  # fmt: skip
        self.assertEqual({tuple(sorted(v)) for v in mine.values()}, {("user",)}, "no address, no session")
        self.assertEqual(values[prom.key("ssh_rate_new_sessions", user="kim")], "5")
        self.assertNotIn(prom.key("ssh_rate_new_sessions", user="svc"), values, "exempt: never counted")
        ssh_rate.metrics(self.cfg, NOW + 4000)
        self.assertEqual(os.listdir(self.cfg["state_dir"]), [], "nothing left: the file goes")

    def test_a_session_counted_while_the_metrics_remove_its_file_is_kept(self):
        """The metrics run removes an empty person's file under its lock; a session()
        that opened the file before and took the lock after wrote into the removed
        file, and the count was lost. It opens the file at the path again."""
        self.login("kim", NOW)
        path = os.path.join(self.cfg["state_dir"], "kim")
        real, calls = ssh_rate.fcntl.flock, []

        def flock(fd, op):
            calls.append(fd)
            if len(calls) == 1:  # the metrics run, holding the lock first, removes the file
                os.unlink(path)
            return real(fd, op)

        with mock.patch.object(ssh_rate.fcntl, "flock", flock):
            ssh_rate.session(self.cfg, "kim", NOW + 1)
        self.assertTrue(os.path.exists(path), "the session's count is in the file at the path")
        self.assertEqual(__import__("json").loads(Path(path).read_text())["sessions"], [NOW + 1])


class WarnLevel(unittest.TestCase):
    def test_the_warn_level_is_the_fraction_up_to_a_whole_session(self):
        """2026-12-09: the role took ceil, the docs round half to even (25 at 0.9: 23, 22)."""
        got = [
            ssh_rate.warn_sessions(r, f) for r, f in ((100, 0.9), (25, 0.9), (5, 0.9), (1, 0.4), (10, 0.7))
        ]
        self.assertEqual(got, [90, 23, 5, 1, 7], "10 x 0.7 is 7.000000000000001, still 7")

    def test_a_config_gives_the_fraction_and_a_count_it_once_gave_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text(__import__("json").dumps({**CFG, "warn_fraction": 0.5}))
            self.assertEqual(ssh_rate.load_config(path)["warn_sessions"], 3)
            path.write_text(__import__("json").dumps({**CFG, "warn_sessions": 1}))
            self.assertEqual(ssh_rate.load_config(path)["warn_sessions"], 3, "retired: the fraction decides")
            path.write_text(__import__("json").dumps({k: v for k, v in CFG.items() if k != "warn_fraction"}))
            with self.assertRaisesRegex(Exception, "warn_fraction is missing"):
                ssh_rate.load_config(path)


if __name__ == "__main__":
    unittest.main()
