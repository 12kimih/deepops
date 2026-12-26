"""cluster_tools.ladder.cancel and the functions of cluster_tools.slurm that name one job
to Slurm, against a slurmctld that takes each form of a job id as the real one does."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/lib"))
from slurm_reply import Controller, record  # noqa: E402
from cluster_tools import ladder, slurm  # noqa: E402


def array(*rest):
    """Array 100: task 3, the last started, has the array's own id."""
    return Controller(record(100, "RUNNING", array=100, task=3), *rest)


class OneJob(unittest.TestCase):
    def cancel(self, ctld, job_id, label=None):
        self.failures = []
        return ladder.cancel(str(job_id), "gpu-idle", self.failures, ctld, label)

    def only(self, ctld, job_id, label=None):
        self.assertTrue(self.cancel(ctld, job_id, label))
        self.assertEqual((ctld.cancelled(), ctld.marked(), self.failures), ([job_id], [job_id], []))

    def refused(self, ctld, job_id, why, label=None):
        self.assertFalse(self.cancel(ctld, job_id, label))
        self.assertEqual((ctld.cancelled(), ctld.marked()), ([], []))
        self.assertEqual(len(self.failures), 1, self.failures)
        self.assertIn(why, self.failures[0])

    def test_the_stand_in_takes_a_bare_array_id_for_every_task(self):
        ctld = array(record(101, "RUNNING", array=100, task=0))
        ctld("scancel", "100")
        self.assertEqual(ctld.cancelled(), [100, 101])

    def test_the_last_started_task_goes_alone_while_siblings_run(self):
        siblings = [record(101 + t, "RUNNING", array=100, task=t) for t in (0, 2)]
        self.only(array(*siblings), 100, label="100_3")
        self.only(array(*siblings), 100)

    def test_the_last_started_task_goes_alone_while_requeued_siblings_wait(self):
        self.only(array(record(101, "PENDING", array=100, task=0)), 100, label="100_3")

    def test_a_task_goes_alone_while_the_rest_of_its_array_has_not_started(self):
        waiting = record(100, "PENDING", array=100, tasks="1-9%1")
        self.only(Controller(waiting, record(101, "RUNNING", array=100, task=0)), 101, label="100_0")

    def test_a_plain_job(self):
        self.only(Controller(record(7, "RUNNING"), record(8, "RUNNING")), 7, label="7")

    def test_one_component_of_a_heterogeneous_job(self):
        def het(config=""):
            return Controller(*(record(50 + n, "RUNNING", het=50, offset=n) for n in range(3)), config=config)

        self.only(het(), 51)
        self.refused(het("SchedulerParameters = whole_hetjob"), 51, "would end 50, 52")
        self.refused(het(), 50, "would end 51, 52")

    def test_component_0_goes_once_the_others_are_gone(self):
        ended = record(51, "COMPLETED", het=50, offset=1)
        self.only(Controller(record(50, "RUNNING", het=50), ended), 50)

    def test_refused_when_the_record_is_gone_or_names_another(self):
        self.refused(Controller(record(8, "RUNNING")), 7, "no record")
        self.refused(Controller(record(101, "RUNNING", array=100, task=0)), 100, "no record")
        self.refused(array(), 100, "it is 100_3 now, not 100_2", label="100_2")
        self.refused(Controller(record(100, "PENDING", array=100, tasks="1-9")), 100, "not one job")

    def test_refused_when_another_person_owns_it(self):
        """An id from a measure (the I/O rule's Prometheus labels) may name another job
        once Slurm's ids start again: the rule names the person it judged."""
        ctld = Controller(record(7, "RUNNING", user_name="bob"))
        self.failures = []
        self.assertFalse(ladder.cancel("7", "io-heavy", self.failures, ctld, user="alice"))
        self.assertEqual((ctld.cancelled(), ctld.marked()), ([], []))
        self.assertEqual(self.failures, ["7 is not cancelled: it is bob's, not alice's"])
        self.assertTrue(ladder.cancel("7", "io-heavy", self.failures, ctld, user="bob"))

    def test_nothing_is_cancelled_of_one_without_a_name(self):
        """Slurm writes the UID for a user the directory did not answer it."""
        for user in ("2004", ""):
            ctld = Controller(record(7, "RUNNING", user_name=user))
            self.failures = []
            self.assertFalse(ladder.cancel("7", "gpu-idle", self.failures, ctld, user=user))
            self.assertEqual((ctld.cancelled(), ctld.marked()), ([], []))
            self.assertIn("has no name", self.failures[0])

    def test_one_that_no_longer_runs_is_left_alone(self):
        for state in (("COMPLETED",), ("COMPLETED", "COMPLETING"), ("PENDING",)):
            ctld = Controller(record(7, *state))
            self.assertFalse(self.cancel(ctld, 7))
            self.assertEqual((ctld.marked(), self.failures, len(ctld.calls)), ([], [], 1), state)

    def test_one_not_as_judged_is_left_alone_and_never_marked(self):
        ctld = Controller(record(7, "RUNNING", admin_comment="a note of an admin"))
        failures = []
        self.assertFalse(ladder.cancel("7", "gpu-idle", failures, ctld, same=lambda _: False))
        self.assertEqual((failures, [c[0] for c in ctld.calls]), ([], ["scontrol"]))
        self.assertEqual(ctld.jobs[0]["admin_comment"], "a note of an admin")

    def test_a_rule_on_jobs_that_wait_takes_only_one_that_does(self):
        tasks = record(100, "PENDING", array=100, tasks="1-9%2")
        for job, name, went in ((record(7, "PENDING"), "7", True), (record(7, "RUNNING"), "7", False),
                                (tasks, "100_[1-9%2]", True)):  # fmt: skip
            with self.subTest(name=name, went=went):
                ctld, failures = Controller(job, record(101, "RUNNING", array=100, task=0)), []
                self.assertEqual(ladder.cancel(name, "unrunnable-job", failures, ctld, waiting=True), went)
                self.assertEqual((ctld.cancelled(), failures), ([job["job_id"]] if went else [], []))
        cut = Controller(record(100, "PENDING", array=100, tasks="1-9,..."))
        self.assertFalse(ladder.cancel("100", "unrunnable-job", failures, cut, waiting=True))
        self.assertIn("not one job", failures[0])

    def test_a_scancel_that_timed_out_may_have_cancelled(self):
        """Its answer lost, the job's record says it: a cancel nobody counted would go
        untold, its own end notice held back by the mark."""
        for took, error in ((True, slurm.Failed), (False, slurm.Failed), (False, slurm.Missing)):
            with self.subTest(took=took, error=error):
                ctld = Controller(record(7, "RUNNING"))

                def run(*cmd, ctld=ctld, took=took, error=error):
                    out = ctld(*cmd) if took or cmd[0] != "scancel" else ""
                    if cmd[0] == "scancel":
                        raise error("no answer in 30 s")
                    return out

                self.assertEqual(self.cancel(run, 7), took)
                self.assertEqual(self.failures, [] if took else ["scancel 7: no answer in 30 s"])
                self.assertEqual(ctld.marked(), [7] if took else [], "a job still running is not marked")

    def test_nobody_can_tell_whether_it_went(self):
        ctld = Controller(record(7, "RUNNING"))

        def run(*cmd):
            if any(c[0] == "scancel" for c in ctld.calls):
                raise slurm.Failed("no answer")
            return ctld(*cmd)

        self.assertIsNone(self.cancel(run, 7))
        self.assertEqual(
            self.failures, ["reading 7 after its scancel, so it is not counted as cancelled: no answer"]
        )

    def test_nothing_is_cancelled_while_slurm_does_not_answer(self):
        def silent(*cmd):
            self.assertNotEqual(cmd[0], "scancel")
            raise slurm.Failed("scontrol: no answer")

        self.assertFalse(self.cancel(silent, 7))
        self.assertEqual(self.failures, ["7 is not cancelled: scontrol: no answer"])


if __name__ == "__main__":
    unittest.main()
