#!/usr/bin/env python3
"""slurm_conf_problems: the Slurm settings that must agree (slurm.conf(5)); the role's
template satisfies them. Pure checks on text; nothing is contacted."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

slurm_conf = in_tree.load("plugins/filter/slurm_conf.py")


def problems(text):
    return slurm_conf.slurm_conf_problems(text)


class Agreement(unittest.TestCase):
    def test_slurms_defaults_agree(self):
        self.assertEqual(problems(""), [])

    def test_unkillable_below_five_message_timeouts(self):
        self.assertEqual(len(problems("MessageTimeout=20\nUnkillableStepTimeout=60")), 1)
        self.assertEqual(problems("MessageTimeout=20\nUnkillableStepTimeout=100"), [])

    def test_health_check_inside_its_interval(self):
        self.assertEqual(len(problems("HealthCheckInterval=60\nHealthCheckTimeout=60")), 1)
        self.assertEqual(problems("HealthCheckInterval=300"), [])
        self.assertEqual(problems("HealthCheckTimeout=600"), [])  # no interval: never runs

    def test_complete_wait_zero_or_past_kill_wait(self):
        self.assertEqual(len(problems("KillWait=120\nCompleteWait=60")), 1)
        self.assertEqual(problems("KillWait=120\nCompleteWait=122"), [])

    def test_batch_start_covers_the_prolog(self):
        self.assertEqual(len(problems("PrologEpilogTimeout=600")), 1)
        self.assertEqual(problems("PrologEpilogTimeout=600\nBatchStartTimeout=600"), [])
        self.assertEqual(
            len(problems("PrologEpilogTimeout=600\nPrologTimeout=900\nBatchStartTimeout=600")), 1
        )

    def test_usage_is_forgotten_by_decay_or_by_a_reset(self):
        self.assertEqual(len(problems("PriorityDecayHalfLife=0")), 1)
        self.assertEqual(problems("PriorityDecayHalfLife=0\nPriorityUsageResetPeriod=MONTHLY"), [])
        self.assertEqual(problems("PriorityDecayHalfLife=14-0"), [])

    def test_metrics_prometheus_can_read(self):
        served = "MetricsType=metrics/openmetrics\n"
        self.assertEqual(problems(served), [])
        self.assertRegex(problems(served + "PrivateData=jobs")[0], "^PrivateData shuts")
        self.assertEqual(
            problems(served + "PrivateData=jobs,usage\nMetricsParameters=ignore_private_data"), []
        )
        # MetricsAuthUsers wins over ignore_private_data (slurm.conf(5) MetricsParameters).
        self.assertRegex(
            problems(served + "MetricsAuthUsers=a\nMetricsParameters=ignore_private_data")[0],
            "^MetricsAuthUsers shuts",
        )
        self.assertEqual(problems("PrivateData=jobs"), [])

    def test_comments_are_not_settings(self):
        self.assertEqual(problems("#PrologEpilogTimeout=600"), [])

    def test_the_role_template_agrees(self):
        text = (ROOT / "roles/slurm/templates/etc/slurm/slurm.conf").read_text()
        self.assertEqual(problems(text), [])


class WithSlurmdbd(unittest.TestCase):
    """What slurmdbd.conf and slurm.conf must say alike (slurmdbd.conf(5))."""

    def problems(self, dbd, conf):
        return slurm_conf.slurm_dbd_conf_problems(dbd, conf)

    def test_an_unset_key_is_slurms_default(self):
        self.assertEqual(self.problems("", ""), [])
        self.assertEqual(self.problems("AuthType=auth/munge", "HashPlugin=hash/k12"), [])

    def test_the_way_messages_are_signed(self):
        self.assertRegex(self.problems("", "AuthType=auth/slurm")[0], "^AuthType is auth/munge in slurmdbd")
        self.assertRegex(self.problems("HashPlugin=hash/sha3", "")[0], "hash/k12 in slurm.conf$")
        self.assertEqual(self.problems("AuthType=auth/slurm", "AuthType=auth/slurm"), [])

    def test_the_protocol_they_meet_on(self):
        both = "CommunicationParameters=NoCtldInAddrAny,EnableIPv6"
        self.assertEqual(self.problems("CommunicationParameters=EnableIPv6", both), [])
        self.assertEqual(
            self.problems("", both), ["CommunicationParameters=EnableIPv6 is in slurm.conf alone"]
        )


if __name__ == "__main__":
    unittest.main()
