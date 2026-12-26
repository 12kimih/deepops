"""Unit tests for cluster_tools.vocab (roles/cluster_tools_lib), no cluster needed."""

import json
import re
import sys
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import vocab  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import repo_scan  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
# Slurm's own names, from the source of the pinned release (scripts/deepops/slurm_names.py).
NAMES = json.loads((ROOT / "tests/cluster-tools/slurm-names.json").read_text())


class SlurmNamesTests(unittest.TestCase):
    """vocab compares with words of Slurm's JSON. A word Slurm never sends matches
    nothing, silently: "MAINT" once left nodes in a maintenance reservation counted as
    schedulable, since the JSON says "MAINTENANCE"."""

    # Words of scontrol's and sinfo's text output that the JSON never gives.
    TEXT_ONLY = frozenset(("FAILING", "INVAL", "DRAINING", "DRAINED"))

    def test_the_names_are_the_pinned_releases(self):
        pinned = yaml.safe_load((ROOT / "roles/slurm/defaults/main.yml").read_text())["slurm_version"]
        self.assertEqual(NAMES["slurm_version"], str(pinned), "run scripts/deepops/slurm_names.py")

    def test_every_node_state_word_is_slurms(self):
        words = vocab.DOWN_FLAGS | vocab.DRAIN_FLAGS | set(vocab.BASE_CLASS)
        slurm = set(NAMES["node_states"]) | set(NAMES["partition_states"])
        self.assertEqual(sorted(words - slurm - self.TEXT_ONLY), [])

    def test_every_job_state_word_is_slurms_and_every_state_has_a_code(self):
        words = set(vocab.JOB_CODES) | vocab.JOB_HOLDS | vocab.JOB_FINISHED
        self.assertEqual(sorted(words - set(NAMES["job_states"])), [])

    def test_every_reason_rule_matches_a_slurm_reason(self):
        dead = [
            (family, p)
            for family, patterns in vocab.REASON_RULES
            for p in patterns
            if p and not any(fnmatchcase(r, p) for r in NAMES["job_reasons"])
        ]
        self.assertEqual(dead, [])
        self.assertEqual(sorted(vocab.ENDED_REASONS - set(NAMES["job_reasons"])), [])

    def test_every_slurm_reason_has_a_family(self):
        other = [
            r
            for r in NAMES["job_reasons"]
            if vocab.reason_class(r) == "other" and r not in vocab.ENDED_REASONS
        ]
        self.assertEqual(other, [], "classify them in vocab.REASON_RULES (or ENDED_REASONS)")


class NodeStateTests(unittest.TestCase):
    def test_classes(self):
        cases = {
            "IDLE": "idle",
            "IDLE+POWERED_DOWN": "idle",
            "MIXED": "mix",
            "ALLOCATED": "alloc",
            "COMPLETING": "alloc",
            "MIXED+DRAIN": "drain",
            "IDLE+DRAIN": "drain",
            "IDLE+MAINTENANCE+RESERVED": "maint",
            "IDLE+DRAIN+MAINTENANCE+RESERVED": "drain",
            "IDLE+REBOOT_REQUESTED": "idle",
            "DOWN+NOT_RESPONDING": "down",
            "MIXED+NOT_RESPONDING": "down",
            "INVAL": "down",
            "UNKNOWN": "down",
            "SOMETHINGNEW": "down",
            "DRAIN": "drain",
            "INACTIVE": "down",
            "UP": "",
            "": "down",
        }
        for state, cls in cases.items():
            with self.subTest(state=state):
                self.assertEqual(vocab.node_class(state), cls)
                self.assertEqual(vocab.node_class(state.split("+") if state else []), cls)

    def test_every_class_is_known_and_explained(self):
        self.assertEqual(set(vocab.NODE_HELP), set(vocab.NODE_CLASSES))
        self.assertTrue(vocab.OPEN_CLASSES < set(vocab.NODE_CLASSES))

    def test_full_state(self):
        self.assertEqual(vocab.node_state(["MIXED", "DRAIN"]), "mixed+drain")

    def test_unavailable_order(self):
        cases = [
            (["IDLE"], None),
            (["IDLE", "NOT_RESPONDING"], None),
            (["IDLE", "MAINTENANCE"], None),
            (["IDLE", "DRAIN"], "drained"),
            (["MIXED", "DRAIN"], "draining"),
            (["COMPLETING", "DRAIN"], "draining"),
            (["IDLE", "FAIL", "DRAIN"], "fail"),
            (["DOWN", "FAIL", "DRAIN"], "down"),
        ]
        for flags, label in cases:
            with self.subTest(flags=flags):
                self.assertEqual(vocab.node_unavailable(flags), label)


class JobStateTests(unittest.TestCase):
    def test_codes_and_holding(self):
        self.assertEqual(vocab.job_code(["RUNNING"]), "R")
        self.assertEqual(vocab.job_code(["COMPLETED", "COMPLETING"]), "CG")
        self.assertEqual(vocab.job_code(["PENDING", "CONFIGURING"]), "CF")
        self.assertEqual(vocab.job_code(["OUT_OF_MEMORY"]), "OOM")
        self.assertTrue(vocab.job_holds(["SUSPENDED"]))
        self.assertFalse(vocab.job_holds(["COMPLETED"]))
        self.assertFalse(vocab.job_holds(["PENDING"]))

    def test_active_is_what_squeue_lists(self):
        self.assertTrue(vocab.job_active(["PENDING"]))
        self.assertTrue(vocab.job_active(["COMPLETED", "COMPLETING"]))
        self.assertFalse(vocab.job_active(["COMPLETED"]))
        self.assertFalse(vocab.job_active(["CANCELLED"]))

    def test_rank(self):
        self.assertEqual([vocab.job_rank(c) for c in ("PD", "R", "CG", "F")], [0, 1, 1, 2])


class ReasonTests(unittest.TestCase):
    def test_families(self):
        cases = {
            "Priority": "wait",
            "Resources": "wait",
            "QOSGrpGRES": "limit",
            "AssocGrpCpuLimit": "limit",
            "QOSMaxGRESPerUser": "limit",
            "QOSMaxGRESPerJob": "over",
            "AssocMaxWallDurationPerJobLimit": "over",
            "PartitionTimeLimit": "over",
            "ReqNodeNotAvail": "nodes",
            "Dependency": "start",
            "BeginTime": "start",
            "JobHeldUser": "held",
            "DependencyNeverSatisfied": "error",
            "InvalidQOS": "error",
            "QOSNotAllowed": "error",
            "SomethingNew": "other",
        }
        for code, family in cases.items():
            with self.subTest(code=code):
                self.assertEqual(vocab.reason_class(code), family)

    def test_every_family_has_title_codes_and_help(self):
        for family in vocab.REASON_CLASSES:
            with self.subTest(family=family):
                self.assertIn(family, vocab.REASON_TITLE)
                self.assertIn(family, vocab.REASON_CODES)
                self.assertIn(family, vocab.REASON_HELP)


class SchedulableTests(unittest.TestCase):
    def test_one_definition_of_where_a_job_can_start(self):
        cases = {
            ("IDLE",): (True, "idle", False), ("MIXED",): (True, "mixed", False),
            ("ALLOCATED",): (True, "allocated", False), ("IDLE", "POWERED_DOWN"): (True, "idle", False),
            ("IDLE", "RESERVED"): (True, "idle", False), ("IDLE", "DRAIN"): (False, "idle", True),
            ("MIXED", "DRAIN"): (False, "mixed", True), ("IDLE", "MAINTENANCE"): (False, "idle", False),
            ("IDLE", "NOT_RESPONDING"): (False, "idle", False), ("DOWN",): (False, "down", False),
            ("FUTURE",): (False, "future", False), (): (False, "unknown", False),
        }  # fmt: skip
        for state, want in cases.items():
            got = (
                vocab.node_schedulable(list(state)),
                vocab.node_base(list(state)),
                vocab.node_drain(list(state)),
            )
            self.assertEqual(got, want, state)
        # The same answer as the class sq counts free capacity by.
        for state in cases:
            self.assertEqual(
                vocab.node_schedulable(list(state)), vocab.node_class(list(state)) in vocab.OPEN_CLASSES
            )


class OutsideSlurmName(unittest.TestCase):
    """GPU use outside Slurm, counted beside the jobs' QoS, has one name: the status
    messages said "Slurm 잡 밖", sq "OUTSIDE SLURM" and "outside", Prometheus "(no job)"
    (2026-12-21), and outside_slurm was the one name beside high, medium and low that was no
    single word (2026-12-24). Every tool takes vocab.OUTSIDE_SLURM; no other spelling of that name
    is written."""

    REFUSED = re.compile(
        r"OUTSIDE SLURM|\} used outside Slurm|\"\(no job\)\"|Slurm 잡 밖 GPU(?! 프로세스)|outside_slurm"
    )
    # The retired labels, read as the name in the windows recorded before.
    RETIRED = 'RETIRED_OUTSIDE_SLURM = ("(no job)", "outside_slurm")'

    def test_the_name_is_a_qos_name(self):
        self.assertRegex(vocab.OUTSIDE_SLURM, r"^[a-z][a-z0-9_]*$")

    def test_no_other_spelling_is_written(self):
        found = []
        for path in repo_scan.tracked("roles", "docs", "scripts", "config.example"):
            if path.suffix not in (".py", ".yml", ".j2", ".md") or path.name == "status_english.py":
                continue  # status_english reads the earlier messages' own words
            for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if self.REFUSED.search(line) and self.RETIRED not in line:
                    found.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:100]}")
        self.assertEqual(found, [], f"write vocab.OUTSIDE_SLURM ({vocab.OUTSIDE_SLURM})")


class Order(unittest.TestCase):
    """GPU types and QoS stand in one order in every table: each person's row had them by
    hours, so a column read down named a different card on every line (2026-12-24)."""

    def test_types_go_by_their_generation_the_oldest_first_its_consumer_cards_before_the_others(self):
        types = ["titan_v", "2080_ti", "v100", "rtx_8000", "", "zz_new", "a10", "h200", "pro_6000", "h100"]
        self.assertEqual(
            sorted(types, key=vocab.gpu_order),
            ["titan_v", "v100", "2080_ti", "rtx_8000", "a10", "h100", "h200", "pro_6000", "zz_new", ""],
        )

    def test_a_model_is_found_in_a_longer_name_and_never_within_another(self):
        self.assertEqual(vocab.gpu_rank("nvidia_a100-sxm4-80gb")[:3], vocab.gpu_rank("a100")[:3])
        self.assertNotEqual(vocab.gpu_rank("a100")[:3], vocab.gpu_rank("a10")[:3])

    def test_qos_stand_by_their_tier_the_use_outside_slurm_after_them(self):
        names = [vocab.OUTSIDE_SLURM, "", "low", "gone", "high_b", "medium", "high_a", "urgent"]
        self.assertEqual(
            sorted(names, key=vocab.qos_order),
            ["low", "medium", "high_a", "high_b", "urgent", "gone", vocab.OUTSIDE_SLURM, ""],
        )

    def test_the_sites_order_of_its_qos_comes_first(self):
        """One it does not name (another cluster's share, a removed one) after its tier's."""
        site = ("normal", "low", "high_b", "high_a", "team1", "urgent")
        names = [vocab.OUTSIDE_SLURM, "", "gone", "low", "high_c", "high_a", "team1", "high_b", "medium"]
        self.assertEqual(
            sorted(names, key=lambda q: vocab.qos_order(q, site)),
            ["low", "high_b", "high_a", "high_c", "team1", "medium", "gone", vocab.OUTSIDE_SLURM, ""],
        )

    def test_a_qos_is_of_the_tier_its_name_says_else_its_own(self):
        names = ("high_t1", "medium", "low", "team1", "urgent")
        self.assertEqual([vocab.qos_tier(q) for q in names], ["high", "medium", "low", "team1", "urgent"])


if __name__ == "__main__":
    unittest.main()
