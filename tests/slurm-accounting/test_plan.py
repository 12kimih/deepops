"""slurm_accounting plans exactly the sacctmgr commands that close the gap.

The module is tested through its pure functions: parse sacctmgr -nP output,
compare it with a spec, and plan commands. Data here is synthetic.
"""

import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

acct = in_tree.load("roles/slurm/library/slurm_accounting.py")

spec_utils = in_tree.load("plugins/module_utils/slurm_accounting_spec.py")


def psv(columns, records):
    """RECORDS ({sacctmgr name: value}) as sacctmgr -nP prints them for format=COLUMNS."""
    names = columns.split(",")
    return "\n".join("|".join(r.get(n, "") for n in names) for r in records)


QOS = psv(
    acct.QOS_FIELDS,
    [
        {"name": "normal", "Priority": "0", "PreemptMode": "cluster", "UsageFactor": "1.000000",
         "GraceTime": "00:00:00", "Description": "Normal QOS default"},
        {"name": "low", "Priority": "0", "PreemptMode": "cluster", "MaxWall": "1-00:00:00",
         "UsageFactor": "1.000000", "GraceTime": "00:00:00", "Description": "low"},
        {"name": "high_a", "Priority": "10000", "Preempt": "low", "PreemptMode": "cluster",
         "GrpTRES": "gres/gpu:x=4,gres/gpu:y=2", "UsageFactor": "1.000000", "GraceTime": "00:00:00",
         "Description": "high_a"},
    ],
)  # fmt: skip
ASSOC = psv(
    acct.ASSOC_FIELDS,
    [
        {"account": "root", "Fairshare": "1", "QOS": "normal"},
        {"account": "root", "user": "root", "Fairshare": "0", "QOS": "normal"},
        {"account": "lab", "parentname": "root", "Fairshare": "parent", "QOS": "low", "DefaultQOS": "low",
         "MaxSubmitJobs": "500"},
        {"account": "a", "parentname": "lab", "Fairshare": "parent", "QOS": "high_a,low", "DefaultQOS": "low"},
        {"account": "a", "user": "alice", "Fairshare": "1", "QOS": "high_a,low", "DefaultQOS": "low"},
        {"account": "a", "user": "bob", "Fairshare": "1", "QOS": "high_a,low", "DefaultQOS": "low"},
    ],
)  # fmt: skip
ACCOUNTS = "\n".join(["root|default root account|root", "lab|lab|lab", "a|team a|lab"])

SPEC = {
    "qos": {
        "normal": {"description": "Normal QOS default"},
        "low": {"max_wall": "1-00:00:00", "description": "low"},
        "high_a": {
            "priority": 10000,
            "preempt": ["low"],
            "grp_tres": {"gres/gpu:x": 4, "gres/gpu:y": 2},
            "description": "high_a",
        },
    },
    "accounts": {
        "lab": {
            "fairshare": "parent",
            "qos": ["low"],
            "default_qos": "low",
            "description": "lab",
            "max_submit_jobs": 500,
        },
        "a": {
            "parent": "lab",
            "fairshare": "parent",
            "qos": ["high_a", "low"],
            "description": "team a",
            "members": ["alice", "bob"],
        },
    },
}


CLUSTER = "c1"


def current():
    q = acct.current_qos(QOS)
    a, u = acct.current_assocs(ASSOC, ACCOUNTS)
    return q, a, u


def plan(spec, prune=False, revoke=(), preempted_grace_time=None):
    cmds, unmanaged = acct.plan(
        spec, *current(), CLUSTER, prune=prune, revoke=revoke, preempted_grace_time=preempted_grace_time
    )
    return [c for c in cmds if not isinstance(c, acct.DefaultAccount)], unmanaged


def copy(data):
    import copy as _copy

    return _copy.deepcopy(data)


class Plan(unittest.TestCase):
    def test_matching_spec_plans_nothing(self):
        cmds, unmanaged = plan(SPEC)
        self.assertEqual(cmds, [])
        self.assertEqual(unmanaged, {"qos": [], "accounts": [], "associations": []})

    def test_a_preempted_qos_gets_kill_waits_grace(self):
        # One value for every way a job is made to stop: a QoS another preempts takes
        # slurm.conf's KillWait as GraceTime; the others stay at 0; its own wins.
        cmds, _ = plan(SPEC, preempted_grace_time=120)
        self.assertEqual(cmds, [["modify", "qos", "where", "name=low", "set", "gracetime=120"]])
        own = copy(SPEC)
        own["qos"]["low"]["grace_time"] = 300
        cmds, _ = plan(own, preempted_grace_time=120)
        self.assertEqual(cmds, [["modify", "qos", "where", "name=low", "set", "gracetime=300"]])
        cmds, _ = plan(SPEC)
        self.assertEqual(cmds, [])

    def test_slurm_times_read_as_seconds(self):
        self.assertEqual(spec_utils.seconds("00:02:00"), 120)
        self.assertEqual(spec_utils.seconds("1-00:00:00"), 86400)
        self.assertEqual(spec_utils.seconds("10"), 600)  # a bare number is minutes, as Slurm reads it
        self.assertEqual(spec_utils.minutes("00:00:30"), 1)  # a limit is never shortened
        self.assertEqual(spec_utils.fmt_seconds(600), "0-00:10:00")

    def test_defaults_state_a_policy_once_and_plan_the_same(self):
        # The same accounts with fairshare: parent stated once instead of per account,
        # and every member's share stated as the policy: nothing to change.
        spec = copy(SPEC)
        for a in spec["accounts"].values():
            del a["fairshare"]
        spec["defaults"] = {"account": {"fairshare": "parent"}, "member": {"fairshare": 1}}
        self.assertEqual(plan(spec), plan(SPEC))
        self.assertEqual(acct.desired_accounts(spec), acct.desired_accounts(SPEC))

    def test_an_account_or_member_of_its_own_overrides_the_default(self):
        spec = copy(SPEC)
        spec["defaults"] = {"account": {"fairshare": "parent"}, "member": {"fairshare": 1}}
        spec["accounts"]["a"]["fairshare"] = 5
        spec["accounts"]["a"]["members"] = ["alice", {"user": "bob", "fairshare": 2}]
        cmds, _ = plan(spec)
        self.assertIn(["modify", "account", "where", "name=a", "cluster=c1", "set", "fairshare=5"], cmds)
        self.assertIn(
            ["modify", "user", "where", "name=bob", "account=a", "cluster=c1", "set", "fairshare=2"], cmds
        )
        self.assertEqual(len(cmds), 2, "alice keeps the default share she has")

    def test_root_never_takes_the_account_defaults(self):
        spec = copy(SPEC)
        spec["accounts"]["root"] = {"qos": ["normal"]}
        spec["defaults"] = {"account": {"fairshare": "parent"}}
        self.assertEqual(acct.desired_accounts(spec)["root"]["fairshare"], 1)

    def test_only_what_can_be_defaulted_is_accepted(self):
        spec = copy(SPEC)
        spec["defaults"] = {"member": {"qos": ["low"]}}
        with self.assertRaisesRegex(ValueError, "defaults.member: qos cannot be defaulted"):
            plan(spec)

    def test_new_qos_are_created_before_preempt_names_them(self):
        s = copy(SPEC)
        s["qos"]["urgent"] = {"priority": 20000, "preempt": ["high_a", "low"]}
        cmds, _ = plan(s)
        self.assertEqual(cmds[0], ["add", "qos", "urgent"])
        self.assertIn(
            [
                "modify",
                "qos",
                "where",
                "name=urgent",
                "set",
                "priority=20000",
                "preempt=high_a,low",
            ],
            cmds,
        )

    def test_a_qos_that_preempts_all_is_above_every_other_one_declared(self):
        """An emergency tier's list, written out, misses the QoS added after it."""
        s = copy(SPEC)
        others = sorted(s["qos"])
        s["qos"]["urgent"] = {"priority": 20000, "preempt": "all"}
        cmds, _ = plan(s)
        self.assertIn(f"preempt={','.join(others)}", next(c for c in cmds if "name=urgent" in c))
        s["qos"]["later"] = {"priority": 0}
        s["accounts"]["a"]["qos"] = [*s["accounts"]["a"].get("qos", []), "later"]
        want = acct.desired_qos(s, 30)
        self.assertEqual(sorted(want["urgent"]["preempt"]), sorted([*others, "later"]))
        self.assertEqual(
            (want["later"]["grace_time"], want["urgent"]["grace_time"]), (30, 0), "preempted, so its grace"
        )
        acct.acct_spec.check_top(s)

    def test_a_partition_s_own_qos_is_no_job_s_so_nothing_preempts_it(self):
        """The GPU partitions' QOS= stood among what the emergency tier preempts, though no
        association may use it and no job runs on it."""
        s = copy(SPEC)
        s["qos"]["urgent"] = {"priority": 20000, "preempt": "all"}
        s["qos"]["gpu"] = {"max_tres_per_user": {"license/high": 1}}
        want = acct.desired_qos(s, 30)
        self.assertNotIn("gpu", want["urgent"]["preempt"])
        self.assertEqual(want["gpu"]["grace_time"], 0, "nor does it take a preempted one's grace")
        s["users"] = {"carol": {"accounts": {"a": {"qos": ["low", "gpu"]}}}}
        self.assertIn("gpu", acct.desired_qos(s, 30)["urgent"]["preempt"], "one person holding it is enough")

    def test_account_priority_and_tres_clearing(self):
        s = copy(SPEC)
        s["accounts"]["a"]["priority"] = 5000
        s["qos"]["high_a"]["grp_tres"] = {"gres/gpu:x": 6}
        cmds, _ = plan(s)
        self.assertIn(
            ["modify", "account", "where", "name=a", f"cluster={CLUSTER}", "set", "priority=5000"], cmds
        )
        self.assertIn(
            ["modify", "qos", "where", "name=high_a", "set", "grptres=gres/gpu:x=6,gres/gpu:y=-1"], cmds
        )

    def test_member_inherits_unless_overridden(self):
        s = copy(SPEC)
        s["accounts"]["a"]["members"] = ["alice", {"user": "bob", "qos": ["low"]}]
        cmds, _ = plan(s)
        self.assertEqual(
            cmds,
            [["modify", "user", "where", "name=bob", "account=a", f"cluster={CLUSTER}", "set", "qos=low"]],
        )

    def test_values_are_raw_arguments_not_shell_quoted(self):
        s = copy(SPEC)
        s["accounts"]["a"]["description"] = "team a's lab"
        s["qos"]["high_a"]["preempt"] = []
        cmds, _ = plan(s)
        self.assertIn(
            ["modify", "account", "where", "name=a", f"cluster={CLUSTER}", "set", "description=team a's lab"],
            cmds,
        )
        self.assertIn(["modify", "qos", "where", "name=high_a", "set", "preempt="], cmds)

    def test_a_description_is_compared_as_slurm_stores_it(self):
        # Lowercased, each single quote a backtick: the same description, read back.
        self.assertTrue(spec_utils.same_text("Every member's GPU jobs", "every member`s gpu jobs"))
        self.assertFalse(spec_utils.same_text("Every member's GPU jobs", "every member`s cpu jobs"))

    def test_new_member_gets_an_association(self):
        s = copy(SPEC)
        s["accounts"]["a"]["members"].append("carol")
        cmds, _ = plan(s)
        self.assertIn(["add", "user", "carol", "account=a", f"cluster={CLUSTER}"], cmds)

    def test_default_account_is_explicit_for_several_accounts(self):
        s = copy(SPEC)
        s["accounts"]["lab"]["members"] = ["alice"]
        with self.assertRaisesRegex(ValueError, "default_account"):
            plan(s)
        s["users"] = {"alice": {"default_account": "a"}}
        cmds, _ = acct.plan(s, *current(), CLUSTER)
        self.assertIn(acct.DefaultAccount(user="alice", account="a"), cmds)

    def test_members_given_per_user_plan_the_same(self):
        s = copy(SPEC)
        del s["accounts"]["a"]["members"]
        s["users"] = {"alice": {"accounts": {"a": None}}, "bob": {"accounts": {"a": {}}}}
        self.assertEqual(plan(s), plan(SPEC))
        s["users"]["bob"]["accounts"]["a"] = {"qos": ["low"]}
        cmds, _ = plan(s)
        self.assertEqual(
            cmds,
            [["modify", "user", "where", "name=bob", "account=a", f"cluster={CLUSTER}", "set", "qos=low"]],
        )

    def test_per_user_member_of_an_undeclared_account_is_refused(self):
        s = copy(SPEC)
        s["users"] = {"carol": {"accounts": {"nope": {}}}}
        with self.assertRaisesRegex(ValueError, "account nope is not declared"):
            plan(s)

    def test_same_association_in_both_forms_is_refused(self):
        s = copy(SPEC)
        s["users"] = {"alice": {"accounts": {"a": {}}}}
        with self.assertRaisesRegex(ValueError, "listed twice"):
            plan(s)

    def test_undefined_qos_is_refused(self):
        s = copy(SPEC)
        s["accounts"]["a"]["qos"] = ["high_a", "low", "nope"]
        with self.assertRaisesRegex(ValueError, "nope"):
            plan(s)

    def test_unmanaged_is_reported_and_pruned_only_on_request(self):
        s = copy(SPEC)
        s["accounts"]["a"]["members"] = ["alice"]
        cmds, unmanaged = plan(s)
        self.assertEqual(unmanaged["associations"], ["bob@a"])
        self.assertFalse(any(c[0] == "delete" for c in cmds))
        cmds, _ = plan(s, prune=True)
        self.assertIn(["delete", "user", "where", "name=bob", f"cluster={CLUSTER}"], cmds)

    def test_a_plan_that_removes_most_of_the_cluster_is_refused(self):
        # A spec that lost its users (people_accounting given the wrong input returned
        # none) asks prune to remove every association: refused before anything runs.
        logins = [f"u{i}" for i in range(20)]
        assoc = psv(
            acct.ASSOC_FIELDS,
            [{"account": "root", "Fairshare": "1", "QOS": "normal"},
             {"account": "root", "user": "root", "Fairshare": "0", "QOS": "normal"},
             {"account": "lab", "parentname": "root", "Fairshare": "parent", "QOS": "low", "DefaultQOS": "low",
              "MaxSubmitJobs": "500"},
             {"account": "a", "parentname": "lab", "Fairshare": "parent", "QOS": "high_a,low", "DefaultQOS": "low"}]
            + [{"account": "a", "user": u, "Fairshare": "1", "QOS": "high_a,low", "DefaultQOS": "low"} for u in logins],
        )  # fmt: skip
        cur = (acct.current_qos(QOS), *acct.current_assocs(assoc, ACCOUNTS))
        s = copy(SPEC)
        s["accounts"]["a"]["members"] = []
        with self.assertRaisesRegex(ValueError, "would remove 20 of the 22"):
            acct.plan(s, *cur, CLUSTER, prune=True, removal_limit=0.25)
        # Meant: the limit raised for the run.
        cmds, _ = acct.plan(s, *cur, CLUSTER, prune=True, removal_limit=1)
        self.assertEqual(sum(c[0] == "delete" for c in cmds), 20)
        # A few people leaving stay under it, on a small cluster too (the floor).
        s["accounts"]["a"]["members"] = logins[:15]
        acct.plan(s, *cur, CLUSTER, prune=True, removal_limit=0.25)
        small = copy(SPEC)
        small["accounts"]["a"]["members"] = []
        acct.plan(small, *current(), CLUSTER, prune=True, removal_limit=0.25)

    def test_new_qos_only_creates_the_missing_qos_and_nothing_else(self):
        # Before slurmctld restarts on partitions naming them: additions only, so a
        # restart put back on the previous configuration finds everything it used.
        s = copy(SPEC)
        s["qos"]["fresh"] = {"priority": 5, "preempt": ["low"]}
        s["accounts"]["a"]["qos"] = ["fresh", "low"]
        cmds, _ = plan(s, prune=True)
        self.assertTrue(any(c[0] in ("modify", "delete") for c in cmds))
        self.assertEqual(acct.new_qos(cmds), [["add", "qos", "fresh"]])

    def test_slurms_own_qos_normal_is_pruned_like_any_other(self):
        # Slurm makes normal with the cluster; a file that does not list it has every job
        # on its own QoS, so normal is unmanaged and goes with prune, as any other does.
        s = copy(SPEC)
        del s["qos"]["normal"]
        s["accounts"]["root"] = {"qos": ["low"]}
        _, unmanaged = plan(s)
        self.assertEqual(unmanaged["qos"], ["normal"])
        cmds, _ = plan(s, prune=True)
        self.assertIn("normal", unmanaged["qos"])  # Converge: when it goes

    def test_a_departing_member_goes_before_the_account_takes_its_default(self):
        # A member leaving the account still held its own QoS list
        # without the account's new default when the account took it, and Slurm refused.
        s = copy(SPEC)
        s["accounts"]["a"]["members"] = ["alice"]
        s["accounts"]["a"]["description"] = "changed"
        cmds, _ = plan(s, prune=True)
        gone = cmds.index(["delete", "user", "where", "name=bob", f"cluster={CLUSTER}"])
        account = next(i for i, c in enumerate(cmds) if c[:2] == ["modify", "account"] and "name=a" in c)
        self.assertLess(gone, account, cmds)

    def test_a_user_leaving_one_account_of_several_loses_that_one(self):
        # bob stays in lab: only the association with a goes. Leaving every account, he
        # goes as a whole, since Slurm keeps a staying user's default account.
        s = copy(SPEC)
        s["accounts"]["a"]["members"] = ["alice"]
        s["accounts"]["lab"]["members"] = ["bob"]
        cmds, _ = plan(s, prune=True)
        deletes = [c for c in cmds if c[:2] == ["delete", "user"]]
        self.assertEqual(
            deletes, [["delete", "user", "where", "name=bob", "account=a", f"cluster={CLUSTER}"]]
        )

    def test_a_revoked_user_loses_their_associations_without_prune(self):
        # Someone who left: their access ends at the deploy, whatever prune says, and
        # nothing else unmanaged goes with them.
        s = copy(SPEC)
        s["accounts"]["a"]["members"] = []
        cmds, unmanaged = plan(s, revoke=["bob"])
        deletes = [c for c in cmds if c[0] == "delete"]
        self.assertEqual(deletes, [["delete", "user", "where", "name=bob", f"cluster={CLUSTER}"]])
        self.assertNotIn("bob@a", unmanaged["associations"])
        self.assertIn("alice@a", unmanaged["associations"])

    def test_an_account_taken_from_a_listed_user_goes_without_prune(self):
        # The roster is where a person's accounts are changed: the one taken away ends at
        # the deploy, after the user's default has moved to one that stays.
        s = copy(SPEC)
        s["accounts"]["a"]["members"] = ["alice"]
        s["accounts"]["lab"]["members"] = ["bob"]
        cmds, unmanaged = acct.plan(s, *current(), CLUSTER)
        gone = ["delete", "user", "where", "name=bob", "account=a", f"cluster={CLUSTER}"]
        self.assertIn(gone, cmds)
        self.assertLess(cmds.index(acct.DefaultAccount("bob", "lab")), cmds.index(gone))
        self.assertEqual(unmanaged["associations"], [])

    def test_an_unlisted_account_left_empty_goes_with_its_record(self):
        # A team taken out of the file whose people all left: nothing of it stays.
        s = copy(SPEC)
        del s["accounts"]["a"]
        cmds, unmanaged = acct.plan(s, *current(), CLUSTER, revoke=["alice", "bob"],
                                    elsewhere={"accounts": set(), "users": set()})  # fmt: skip
        self.assertEqual(cmds[-1], ["delete", "account", "where", "name=a"])
        self.assertEqual(unmanaged["accounts"], [])
        # On a database that holds the account on another cluster too, it goes here alone.
        cmds, _ = acct.plan(s, *current(), CLUSTER, revoke=["alice", "bob"],
                            elsewhere={"accounts": {"a"}, "users": set()})  # fmt: skip
        self.assertEqual(cmds[-1], ["delete", "account", "where", "name=a", f"cluster={CLUSTER}"])

    def test_an_unlisted_account_someone_still_holds_stays_reported(self):
        s = copy(SPEC)
        del s["accounts"]["a"]
        cmds, unmanaged = plan(s, revoke=["bob"])
        self.assertFalse(any(c[:2] == ["delete", "account"] for c in cmds), cmds)
        self.assertEqual((unmanaged["accounts"], unmanaged["associations"]), (["a"], ["alice@a"]))

    def test_an_unlisted_account_with_a_sub_account_that_stays_stays(self):
        self.assertEqual(
            acct.emptied_accounts(["lab", "a"], {"lab": {"parent": "root"}, "a": {"parent": "lab"}},
                                  {"bob": {"a": {}}}, {}, prune=False),
            set(),
        )  # fmt: skip
        self.assertEqual(
            acct.emptied_accounts(["lab", "a"], {"lab": {"parent": "root"}, "a": {"parent": "lab"}},
                                  {"bob": {"a": {}}}, {"bob": ["a"]}, prune=False),
            {"lab", "a"},
        )  # fmt: skip

    def test_records_with_no_association_anywhere_go(self):
        everywhere = "c1|root|\nc1|root|root\nc1|a|alice\nold|b|bob\nold|b|"
        accounts = "\n".join(["root|r|r", "a|a|a", "b|b|b", "stale|s|s"])
        users = "root\nalice\nbob\ncarol"
        elsewhere, orphans = acct.assoc_scope(
            acct.rows(everywhere, "cluster,account,user"), accounts, users, "C1"
        )
        self.assertEqual(elsewhere, {"accounts": {"b"}, "users": {"bob"}})
        self.assertEqual(orphans, {"accounts": {"stale"}, "users": {"carol"}})
        cmds, _ = acct.plan(SPEC, *current(), CLUSTER, elsewhere=elsewhere,
                            orphans={"accounts": {"stale", "lab"}, "users": {"carol", "alice"}})  # fmt: skip
        self.assertEqual(
            [c for c in cmds if not isinstance(c, acct.DefaultAccount)],
            [["delete", "account", "where", "name=stale"], ["delete", "user", "where", "name=carol"]],
            "a record the spec lists is given its association instead",
        )

    def test_what_another_cluster_of_the_database_did_first_is_no_failure(self):
        """Five controllers deleted one QoS at once; four were told there was none."""
        for said in (" Nothing deleted\n", " Nothing new added.\n", "  Nothing modified\n"):
            self.assertTrue(acct.already_so(said), said)
        self.assertFalse(acct.already_so(" Error with request: Job(s) active, cancel job(s) before remove\n"))
        self.assertFalse(acct.already_so("sacctmgr: error: slurm_persist_conn_open: Connection refused"))

    def test_a_delete_refused_for_running_jobs_is_kept_for_the_next_run(self):
        refusal = " Error with request: Job(s) active, cancel job(s) before remove\n"
        self.assertTrue(acct.still_running(["delete", "user", "where", "name=bob"], refusal))
        self.assertFalse(acct.still_running(["delete", "account", "where", "name=a"], refusal))
        self.assertFalse(acct.still_running(["delete", "user", "where", "name=bob"], "Error: Unknown"))

    def test_parents_are_created_before_children(self):
        s = copy(SPEC)
        s["accounts"]["b1"] = {"parent": "b", "fairshare": "parent"}
        s["accounts"]["b"] = {"parent": "lab", "fairshare": "parent"}
        cmds, _ = plan(s)
        adds = [c[2] for c in cmds if c[:2] == ["add", "account"]]
        self.assertEqual(adds, ["b", "b1"])

    def test_max_submit_jobs_is_set_and_cleared(self):
        s = copy(SPEC)
        s["accounts"]["lab"]["max_submit_jobs"] = 200
        cmds, _ = plan(s)
        self.assertIn(
            ["modify", "account", "where", "name=lab", f"cluster={CLUSTER}", "set", "maxsubmitjobs=200"], cmds
        )
        del s["accounts"]["lab"]["max_submit_jobs"]
        cmds, _ = plan(s)
        self.assertIn(
            ["modify", "account", "where", "name=lab", f"cluster={CLUSTER}", "set", "maxsubmitjobs=-1"], cmds
        )

    def test_qos_tiers_must_not_overlap(self):
        s = copy(SPEC)
        s["qos"]["urgent"] = {"priority": 20000, "preempt": ["high_a", "low"]}
        s["accounts"]["a"]["priority"] = 5000
        flags = ["NO_NORMAL_QOS", "NO_NORMAL_ASSOC"]
        weights = {"qos": 1, "assoc": 1, "fairshare": 1000, "age": 100}
        self.assertIsNone(acct.check_qos_tiers(s, weights, flags))
        s["accounts"]["a"]["priority"] = 9000
        self.assertRegex(acct.check_qos_tiers(s, weights, flags), "overlap")
        # The old setup: normalised QoS with hotfix at 100000, so high scored
        # 10000/100000 x 10000 = 1000, no more than fairshare could add.
        s["accounts"]["a"]["priority"] = None
        s["qos"]["urgent"]["priority"] = 100000
        self.assertRegex(acct.check_qos_tiers(s, {"qos": 10000, "fairshare": 1000}, []), "overlap")

    def test_typed_gres_limits_need_their_total(self):
        # SPEC's high_a caps gres/gpu:x=4 and gres/gpu:y=2 only: an untyped request
        # counts against neither.
        s = copy(SPEC)
        tracked = ["gres/gpu", "gres/gpu:x", "gres/gpu:y"]
        self.assertEqual(acct.check_tres_limits(s, tracked), [])
        errors = acct.check_tres_limits(s, tracked, totals=True)
        self.assertEqual(len(errors), 1)
        self.assertRegex(errors[0], r"qos high_a: grp_tres .* add gres/gpu \(at most 6")
        s["qos"]["high_a"]["grp_tres"]["gres/gpu"] = 6
        self.assertEqual(acct.check_tres_limits(s, tracked, totals=True), [])
        s["qos"]["high_a"]["grp_tres"]["gres/gpu"] = 4  # below the sum: stricter, allowed
        self.assertEqual(acct.check_tres_limits(s, tracked, totals=True), [])
        s["qos"]["high_a"]["grp_tres"]["gres/gpu"] = 7
        self.assertRegex(acct.check_tres_limits(s, tracked, totals=True)[0], "above the sum")
        # A per-user limit is held to the same.
        s["qos"]["high_a"]["grp_tres"]["gres/gpu"] = 6
        s["qos"]["high_a"]["max_tres_per_user"] = {"gres/gpu:x": 2}
        self.assertRegex(acct.check_tres_limits(s, tracked, totals=True)[0], "max_tres_per_user limits types")

    def test_limits_only_on_tracked_tres(self):
        s = copy(SPEC)
        # cpu and mem are tracked by default; a GRES only once AccountingStorageTRES names it.
        s["qos"]["high_a"]["grp_tres"].update({"cpu": 64, "mem": 1024})
        self.assertEqual(acct.check_tres_limits(s, ["gres/gpu", "gres/gpu:x", "gres/gpu:y"]), [])
        errors = acct.check_tres_limits(s, ["gres/gpu", "gres/gpu:x"])
        self.assertEqual(len(errors), 1)
        self.assertRegex(errors[0], "gres/gpu:y, which AccountingStorageTRES does not track")
        self.assertEqual(len(acct.check_tres_limits(s, [])), 2)
        self.assertEqual(acct.check_tres_limits(s, None), [])  # not given: not checked

    def test_a_setting_slurm_conf_leaves_without_effect(self):
        # Slurm takes each of these without a word and acts on none (accounting.html "Limit
        # Enforcement": "even if you have limits set, they will not be enforced").
        weights = {"qos": 1, "fairshare": 1000, "assoc": 1}
        on = ["associations", "limits", "qos"]
        s = copy(SPEC)
        s["accounts"]["a"]["priority"] = 5
        s["accounts"]["a"]["fairshare"] = 3
        self.assertEqual(acct.check_effect(s, on, "preempt/qos", weights), [])
        self.assertEqual(acct.check_effect(s, ["ALL"], "preempt/qos", weights), [])
        self.assertEqual(acct.check_effect(s, ["safe", "qos"], "preempt/qos", weights), [])
        self.assertEqual(acct.check_effect(s, None), [])  # not given: not checked
        errors = acct.check_effect(s, ["associations", "qos"], "preempt/qos", weights)
        self.assertEqual(len(errors), 1)
        self.assertRegex(errors[0], "no limits: .* sets .*qos high_a grp_tres")
        self.assertRegex(
            acct.check_effect(s, ["limits"], "preempt/qos", weights)[0], "no qos: .* account a qos"
        )
        errors = acct.check_effect(s, on, "", weights)
        self.assertEqual(len(errors), 1)
        self.assertRegex(errors[0], "PreemptType is not preempt/qos: .* sets qos high_a preempt$")
        self.assertEqual(len(acct.check_effect(s, on, "preempt/partition_prio", weights)), 1)
        errors = acct.check_effect(s, on, "preempt/qos", {})
        self.assertEqual(len(errors), 2)
        self.assertRegex(" ".join(errors), "PriorityWeightFairshare is 0")
        self.assertRegex(" ".join(errors), "PriorityWeightAssoc is 0: .* sets account a priority$")
        # Without preemption the QoS's own order counts by its weight alone.
        self.assertRegex(" ".join(acct.check_effect(s, on, "", {})), "PriorityWeightQOS is 0")

    def test_an_accounting_file_of_names_alone_needs_nothing(self):
        spec = {
            "qos": {"low": {"description": "low"}},
            "accounts": {"a": {"description": "a", "default_qos": "low"}},
        }
        self.assertEqual(acct.check_effect(spec, []), [])

    def test_a_list_of_every_qos_withholds_none(self):
        spec = {"qos": {"low": {}, "high": {}}, "accounts": {"a": {"qos": ["low", "high"]}}}
        self.assertEqual(acct.check_effect(spec, []), [])
        spec["accounts"]["a"]["qos"] = ["low"]
        self.assertRegex(acct.check_effect(spec, [])[0], "no qos: .* sets account a qos$")

    def test_every_need_has_its_reason(self):
        self.assertEqual({f.needs for f in spec_utils.FIELDS} - {""}, set(spec_utils.IDLE))

    def test_descriptions_compare_without_case(self):
        # sacctmgr stores QoS descriptions lowercased; a capitalised spec is not a change.
        s = copy(SPEC)
        s["qos"]["high_a"]["description"] = "High_A"
        self.assertEqual(plan(s)[0], [])

    def test_inherited_limits_are_not_cleared(self):
        # Read with wopl, a child shows only limits set on it; an inherited one is blank
        # and must stay so, since the spec does not set it on the child either.
        cmds, _ = plan(SPEC)
        self.assertFalse(any("maxsubmitjobs=-1" in c for cmd in cmds for c in cmd))

    def test_root_account_is_converged_never_created(self):
        s = copy(SPEC)
        s["accounts"]["root"] = {"qos": ["normal"], "members": [{"user": "root", "fairshare": 1}]}
        cmds, unmanaged = plan(s)
        self.assertFalse(any(c[:2] == ["add", "account"] or "parent=" in " ".join(c) for c in cmds))
        self.assertIn(
            [
                "modify",
                "user",
                "where",
                "name=root",
                "account=root",
                f"cluster={CLUSTER}",
                "set",
                "fairshare=1",
            ],
            cmds,
        )
        self.assertEqual(unmanaged["associations"], [])

    def test_time_parsing(self):
        self.assertEqual(spec_utils.minutes("1-00:00:00"), 1440)
        self.assertEqual(spec_utils.minutes("02:30:00"), 150)
        self.assertEqual(spec_utils.minutes("UNLIMITED"), None)
        self.assertEqual(spec_utils.fmt_minutes(1440), "1-00:00:00")
        # After a day count the first field is hours: 2-12 is two and a half days.
        self.assertEqual(spec_utils.minutes("2-12"), 3600)
        self.assertEqual(spec_utils.minutes("2-12:30"), 3630)
        self.assertEqual(spec_utils.minutes("90"), 90)
        self.assertEqual(spec_utils.minutes("90:30"), 91)  # MM:SS, seconds round up

    def test_a_new_qos_gets_its_preempt_mode_on_creation(self):
        s = copy(SPEC)
        s["qos"]["urgent"] = {"priority": 20000, "preempt_mode": "requeue"}
        cmds, _ = plan(s)
        self.assertTrue(any("preemptmode=requeue" in cmd for cmd in cmds))

    def test_prune_deletes_children_before_parents(self):
        s = copy(SPEC)
        del s["accounts"]["a"], s["accounts"]["lab"]
        cmds, _ = plan(s, prune=True)
        deleted = [c[3] for c in cmds if c[:2] == ["delete", "account"]]
        self.assertEqual(deleted, ["name=a", "name=lab"])


# One value of each kind as a spec states it, and as `sacctmgr -nP show` prints it once set.
SAMPLES = {
    "count": (3, "3"),
    "TRES map": ({"cpu": 4, "mem": "1G"}, "cpu=4,mem=1G"),
    "TRES map (minimum)": ({"gres/gpu": 1}, "gres/gpu=1"),
    "time (minutes)": ("2-00:00:00", "2-00:00:00"),
    "time (seconds)": ("00:10:00", "00:10:00"),
    "seconds": (30, "00:00:30"),
    "number": (0.5, "0.500000"),
    "flags": (["DenyOnLimit"], "DenyOnLimit"),
    "names": (["low"], "low"),
    "mode": ("requeue", "requeue"),
    "name": ("low", "low"),
    "text": ("x", "x"),
    "shares": (5, "5"),
}
# What a limit left out of the spec is set to: sacctmgr(1) "set a new value of -1", a TRES
# one TRES at a time; Preempt and QosLevel to ''.
CLEARED = {
    "count": "-1",
    "TRES map": "cpu=-1,mem=-1",
    "TRES map (minimum)": "gres/gpu=-1",
    "time (minutes)": "-1",
    "time (seconds)": "-1",
    "number": "-1",
    "flags": "-1",
    "names": "",
}
# A setting Slurm gives a value when it is unset goes back to that value.
DEFAULTED = {
    "priority": "0",
    "usage_factor": "1.0",
    "grace_time": "0",
    "preempt_mode": "cluster",
    "fairshare": "1",
}


def cleared(f):
    if f.key in DEFAULTED and f.default is not None:
        return DEFAULTED[f.key]
    return CLEARED.get(f.kind.name)


def qos_text(**columns):
    base = {
        "name": "q",
        "Priority": "0",
        "PreemptMode": "cluster",
        "UsageFactor": "1.000000",
        "GraceTime": "00:00:00",
    }
    return psv(
        acct.QOS_FIELDS,
        [{"name": "low", **{k: v for k, v in base.items() if k != "name"}}, {**base, **columns}],
    )


def assoc_text(**columns):
    """Root, account a and its member alice; alice shows the QoS she inherits from root."""
    return psv(acct.ASSOC_FIELDS, [
        {"account": "root", "Fairshare": "1", "QOS": "low"},
        {"account": "a", "parentname": "root", "Fairshare": "1", **columns},
        {"account": "a", "user": "alice", "Fairshare": "1", "QOS": "low", **columns},
    ])  # fmt: skip


class EveryField(unittest.TestCase):
    """Each setting of the table is read, compared, set and cleared by the table alone."""

    def plan(self, spec, qos="", assoc="", accounts="a|x|y"):
        cur_qos = acct.current_qos(qos or qos_text())
        cur_accounts, cur_users = acct.current_assocs(assoc or assoc_text(), accounts)
        cmds, _ = acct.plan(spec, cur_qos, cur_accounts, cur_users, CLUSTER)
        return [c for c in cmds if not isinstance(c, acct.DefaultAccount)]

    def test_every_kind_has_samples(self):
        self.assertEqual({f.kind.name for f in spec_utils.FIELDS}, set(SAMPLES))

    def test_each_qos_setting_is_kept_and_cleared(self):
        for f in spec_utils.fields(spec_utils.QOS):
            value, printed = SAMPLES[f.kind.name]
            if f.key == "preempt_mode":
                value, printed = "requeue", "requeue"
            with self.subTest(field=f.key):
                spec = {"qos": {"low": {}, "q": {f.key: value}}}
                self.assertEqual(
                    self.plan(spec, qos_text(**{f.name: printed})), [], "set as stated: nothing to do"
                )
                changed = self.plan(spec)
                self.assertEqual(len(changed), 1)
                self.assertEqual(changed[0][:5], ["modify", "qos", "where", "name=q", "set"])
                self.assertTrue(changed[0][5].startswith(f"{f.name.lower()}="), changed)
                if cleared(f) is not None and not f.keep:
                    gone = self.plan({"qos": {"low": {}, "q": {}}}, qos_text(**{f.name: printed}))
                    self.assertEqual(gone, [["modify", "qos", "where", "name=q", "set",
                                             f"{f.name.lower()}={cleared(f)}"]])  # fmt: skip

    def test_each_association_setting_is_kept_and_cleared_on_accounts_and_members(self):
        for f in spec_utils.fields(spec_utils.ASSOC):
            value, printed = SAMPLES[f.kind.name]
            if f.key == "qos":  # another than the one alice inherits
                value, printed = ["q"], "q"
            with self.subTest(field=f.key):
                member = {"user": "alice", f.key: value}
                spec = {"qos": {"low": {}, "q": {}}, "accounts": {"a": {f.key: value, "members": [member]}}}
                self.assertEqual(self.plan(spec, assoc=assoc_text(**{f.name: printed})), [])
                changed = self.plan(spec)
                # Members first: an account's default QoS is checked against them.
                self.assertEqual([c[1] for c in changed], ["user", "account"], changed)
                self.assertTrue(all(c[-1].startswith(f"{f.name.lower()}=") for c in changed), changed)
                if cleared(f) is not None and not f.keep:
                    bare = {"qos": {"low": {}, "q": {}}, "accounts": {"a": {"members": ["alice"]}}}
                    gone = self.plan(bare, assoc=assoc_text(**{f.name: printed}))
                    self.assertEqual([c[-1] for c in gone], [f"{f.name.lower()}={cleared(f)}"] * 2)

    def test_members_take_their_qos_before_the_account_takes_its_default(self):
        # The account's new default QoS (low) set before its members,
        # who listed their own QoS without it, had it: Slurm refused ("These associations
        # don't have access to their default qos").
        spec = {"qos": {"low": {}, "q": {}},
                "accounts": {"a": {"qos": ["low", "q"], "default_qos": "low",
                                   "members": [{"user": "alice", "qos": ["low", "q"]}]}}}  # fmt: skip
        changed = self.plan(spec, assoc=assoc_text(QOS="q"))
        order = [(c[1], next(x for x in c if x.startswith("name="))) for c in changed if c[0] == "modify"]
        self.assertLess(order.index(("user", "name=alice")), order.index(("account", "name=a")), changed)

    def test_accounts_take_their_settings_children_before_parents(self):
        spec = {"qos": {"low": {}},
                "accounts": {"lab": {"max_jobs": 3}, "a": {"parent": "lab", "max_jobs": 3}}}  # fmt: skip
        names = [c[3] for c in self.plan(spec) if c[:2] == ["modify", "account"]]
        self.assertLess(names.index("name=a"), names.index("name=lab"), names)

    def test_a_member_limit_from_the_defaults_or_its_own(self):
        spec = {"qos": {"low": {}}, "defaults": {"member": {"max_jobs": 2}},
                "accounts": {"a": {"members": ["alice"]}}}  # fmt: skip
        self.assertEqual(self.plan(spec, assoc=assoc_text(MaxJobs="2"))[:1],
                         [["modify", "account", "where", "name=a", f"cluster={CLUSTER}", "set", "maxjobs=-1"]])  # fmt: skip
        spec["accounts"]["a"]["members"] = [{"user": "alice", "max_jobs": 1}]
        self.assertIn(["modify", "user", "where", "name=alice", "account=a", f"cluster={CLUSTER}", "set",
                       "maxjobs=1"], self.plan(spec, assoc=assoc_text(MaxJobs="2")))  # fmt: skip

    def test_memory_compares_in_mib_whatever_its_unit(self):
        for stated in ("256G", 262144, "262144M", "0.25T"):
            with self.subTest(stated=stated):
                spec = {"qos": {"low": {}, "q": {"max_tres_per_user": {"mem": stated}}}}
                self.assertEqual(self.plan(spec, qos_text(MaxTRESPU="mem=256G")), [])
        spec = {"qos": {"low": {}, "q": {"max_tres_per_user": {"mem": "128G", "cpu": 8}}}}
        self.assertEqual(self.plan(spec, qos_text(MaxTRESPU="mem=256G")),
                         [["modify", "qos", "where", "name=q", "set", "maxtrespu=cpu=8,mem=131072"]])  # fmt: skip

    def test_a_key_the_table_does_not_hold_fails(self):
        for spec, where in (
            ({"qos": {"q": {"max_tres_per_usr": {"cpu": 1}}}}, "qos.q: unknown key max_tres_per_usr"),
            ({"accounts": {"a": {"maxjobs": 1}}}, "accounts.a: unknown key maxjobs"),
            ({"accounts": {"a": {"members": [{"user": "alice", "max_job": 1}]}}},
             "accounts.a.members.alice: unknown key max_job"),
            ({"accounts": {"a": {}}, "users": {"alice": {"accounts": {"a": {"grp_tres": 4}}}}},
             "users.alice.accounts.a.grp_tres: a mapping"),
            ({"qos": {"q": {"max_jobs_per_user": -1}}}, "qos.q.max_jobs_per_user: -1 is not a whole number"),
            ({"qos": {"q": {"grp_wall": "soon"}}}, "qos.q.grp_wall: 'soon' is not a Slurm time"),
        ):  # fmt: skip
            with self.subTest(where=where), self.assertRaisesRegex(ValueError, where):
                self.plan(spec)
        with self.assertRaisesRegex(ValueError, "the spec: unknown key qoss"):
            spec_utils.check_top({"qoss": {}})
        with self.assertRaisesRegex(ValueError, "users.alice: unknown key default_acount"):
            spec_utils.check_top({"users": {"alice": {"default_acount": "a"}}})

    def test_a_tres_limit_of_an_association_is_checked_too(self):
        spec = {"accounts": {"a": {"grp_tres": {"gres/gpu": 4}, "members": [{"user": "alice",
                                                                             "max_tres_per_job": {"license/x": 1}}]}}}  # fmt: skip
        errors = acct.check_tres_limits(spec, ["gres/gpu"])
        self.assertEqual(len(errors), 1, errors)
        self.assertRegex(errors[0], "^alice@a: max_tres_per_job limits license/x")
        spec["accounts"]["a"]["grp_tres"] = {"gres/gpu:x": 4}
        self.assertRegex(
            acct.check_tres_limits(spec, None, totals=True)[0], "^account a: grp_tres limits types"
        )

    def test_an_account_with_no_qos_stated_as_none_stays_converged(self):
        spec = {"qos": {"low": {}, "q": {}}, "accounts": {"a": {"qos": []}}}
        self.assertEqual(self.plan(spec, assoc=assoc_text()), [])
        self.assertEqual(self.plan(spec, assoc=assoc_text(QOS="low"))[0][-1], "qos=")

    def test_an_account_without_a_qos_of_its_own_has_the_one_above_it(self):
        # A tier the file no longer names stayed on the accounts that once had it, and with
        # them the QoS itself, which nothing deletes while an account holds it.
        spec = {"qos": {"low": {}, "q": {}}, "accounts": {
            "lab": {"qos": ["low"], "default_qos": "low"}, "a": {"parent": "lab"}}}  # fmt: skip
        changed = [c for c in self.plan(spec, assoc=assoc_text(QOS="low,q")) if "name=a" in c]
        self.assertEqual([x for c in changed for x in c if "qos=" in x], ["qos=low", "defaultqos=low"])
        settled = self.plan(spec, assoc=assoc_text(QOS="low", DefaultQOS="low"))
        self.assertEqual([x for c in settled if "name=a" in c for x in c if "qos=" in x], [])

    def test_an_account_no_one_gives_a_qos_keeps_what_it_has(self):
        spec = {"qos": {"low": {}, "q": {}}, "accounts": {"lab": {}, "a": {"parent": "lab"}}}
        self.assertEqual(
            [c for c in self.plan(spec, assoc=assoc_text(QOS="low,q")) if any("qos=" in x for x in c)], []
        )

    def test_a_minimum_needs_no_total(self):
        spec = {"qos": {"q": {"min_tres_per_job": {"gres/gpu:x": 1}}}}
        self.assertEqual(acct.check_tres_limits(spec, None, totals=True), [])

    def test_the_table_names_each_setting_once(self):
        for on in (spec_utils.QOS, spec_utils.ASSOC, spec_utils.ACCOUNT):
            entity = spec_utils.fields(on)
            for attr in ("key", "name", "header"):
                values = [getattr(f, attr) for f in entity]
                self.assertEqual(len(values), len(set(values)), f"{on}: a {attr} twice")
        self.assertEqual(acct.QOS_FIELDS.split(",")[1:], [f.name for f in spec_utils.fields(spec_utils.QOS)])


class RunningLimits(unittest.TestCase):
    def limits(self, **spec):
        base = {"qos": {"low": {}}, "accounts": {"root": {}, "lab": {"members": ["alice"]}}}
        return spec_utils.limits_running({**base, **spec})

    def test_none_where_only_one_job_the_queue_or_root_is_capped(self):
        self.assertFalse(self.limits())
        self.assertFalse(self.limits(qos={"low": {"max_wall": "1-0", "max_submit_jobs_per_user": 9}}))
        self.assertFalse(self.limits(accounts={"root": {"max_jobs": 5}, "lab": {"max_submit_jobs": 500}}))

    def test_one_of_a_qos_an_account_a_member_or_the_defaults(self):
        for spec in (
            {"qos": {"low": {"max_tres_per_user": {"gres/gpu": 8}}}},
            {"qos": {"low": {"grp_tres": {"gres/gpu": 8}}}},
            {"accounts": {"lab": {"max_jobs": 5}}},
            {"accounts": {"lab": {"members": [{"user": "alice", "max_jobs": 5}]}}},
            {"defaults": {"member": {"max_jobs": 5}}},
        ):
            self.assertTrue(self.limits(**spec), spec)


class TiersAndTeams(unittest.TestCase):
    """An account is a team, a QoS a tier (qos.<name>.jobs, accounts.<name>.qos_gpus): what
    Slurm has no setting for becomes a license and a limit on it."""

    SPEC = {
        "qos": {
            "low": {"jobs": {"cpu": {"max_wall": "30-0"}, "gpu": {"max_wall": "1-0"}}},
            "medium": {"jobs": {"cpu": {"max_wall": "7-0", "max_cpus_per_user": 256}}},
            "high": {
                "jobs": {"cpu": {"max_wall": "1-0", "max_cpus_per_user": 128}, "gpu": {"max_wall": "7-0"}},
                "max_tres_per_user": {"node": 4},
            },
            "urgent": {"max_wall": "9-0"},
        },
        "accounts": {
            "lab": {"qos": ["low", "high"]},
            "a": {"parent": "lab", "grp_tres": {"node": 9}, "qos_gpus": {"high": {"x": 8, "y": 3}}},
            "a1": {"parent": "a"},
            "a2": {"parent": "a", "qos_gpus": {"high": {"x": 2, "y": 5}}},
            "p": {"parent": "lab", "qos_gpus": {"high": {"x": 0}}},
        },
    }

    def but(self, part, name, **keys):
        """SPEC with KEYS put in one of its QoS or accounts."""
        return {**self.SPEC, part: {**self.SPEC[part], name: {**self.SPEC[part][name], **keys}}}

    def test_a_tier_lasts_as_long_as_its_longest_kind_and_counts_cpus_by_license(self):
        qos = spec_utils.desired_qos(self.SPEC)
        days = {n: q["max_wall"] // 1440 for n, q in qos.items()}
        self.assertEqual(days, {"low": 30, "medium": 7, "high": 7, "urgent": 9})
        self.assertEqual(qos["high"]["max_tres_per_user"], {"node": 4, "license/cpu": 128})
        self.assertEqual(qos["medium"]["max_tres_per_user"], {"license/cpu": 256})
        self.assertFalse(qos["low"]["max_tres_per_user"])

    def test_a_kind_without_a_longest_time_leaves_the_tier_none(self):
        spec = self.but("qos", "high", jobs={"cpu": {"max_wall": "1-0"}, "gpu": {}})
        self.assertIsNone(spec_utils.desired_qos(spec)["high"]["max_wall"])

    def test_a_teams_gpus_are_a_limit_on_the_license_of_that_tier(self):
        accounts = spec_utils.desired_accounts(self.SPEC)
        self.assertEqual(accounts["a"]["grp_tres"], {"node": 9, "license/high_x": 8, "license/high_y": 3})
        self.assertEqual(accounts["p"]["grp_tres"], {"license/high_x": 0})
        self.assertFalse(accounts["a1"].get("grp_tres"))

    def test_the_licenses_are_those_the_limits_count_by(self):
        self.assertEqual(spec_utils.licenses(self.SPEC), ["cpu", "high_x", "high_y"])
        self.assertEqual(spec_utils.licenses(SPEC), [])

    def test_a_job_is_held_to_the_smaller_limit_over_it(self):
        held = spec_utils.quotas_held_to(self.SPEC)
        self.assertEqual(held["a1"], {"high": {"x": (8, "a"), "y": (3, "a")}})
        self.assertEqual(held["a2"], {"high": {"x": (2, "a2"), "y": (3, "a")}})
        self.assertNotIn("lab", held)

    def test_what_cannot_be_meant_is_refused(self):
        for part, name, keys, why in (
            ("qos", "high", {"max_wall": "1-0"}, "not both"),
            ("qos", "high", {"jobs": {"tpu": {}}}, "cpu and gpu"),
            ("qos", "high", {"jobs": {}}, "cpu and gpu"),
            ("qos", "high", {"jobs": {"gpu": {"max_cpus_per_user": 1}}}, "max_wall"),
            ("qos", "high", {"jobs": {"cpu": {"max_wall": "soon"}}}, "high.jobs.cpu"),
            ("qos", "high", {"max_tres_per_user": {"license/cpu": 1}}, "max_cpus_per_user"),
            ("accounts", "a", {"qos_gpus": {"higher": {"x": 1}}}, "no QoS"),
            ("accounts", "a", {"qos_gpus": {"medium": {"x": 1}}}, "no job with GPUs"),
            ("accounts", "a", {"qos_gpus": {"high": {"x": -1}}}, "high.x"),
            ("accounts", "a", {"qos_gpus": {"high": {"x,y": 1}}}, "GPU type"),
            ("accounts", "a", {"grp_tres": {"license/high_x": 1}}, "qos_gpus says it"),
        ):
            with self.subTest(why=why, keys=keys), self.assertRaisesRegex(ValueError, why):
                spec = self.but(part, name, **keys)
                spec_utils.desired_qos(spec)
                spec_utils.desired_accounts(spec)


class DefaultAccount(unittest.TestCase):
    def test_it_is_set_in_this_cluster_alone(self):
        """A new person's was set in every cluster the database holds; one of
        them, the cluster's old name, refused, and the run ended there."""
        self.assertEqual(acct.default_account("eve", "ops", "c1"),
                         ["modify", "user", "where", "name=eve", "cluster=c1", "set", "defaultaccount=ops"])  # fmt: skip

    def test_a_default_is_set_where_it_differs_in_the_cluster_planned(self):
        planned = [["add", "user", "eve", "account=ops", "cluster=c1"], acct.DefaultAccount("eve", "ops"),
                   acct.DefaultAccount("bob", "a")]  # fmt: skip
        self.assertEqual(acct.commands(planned, {"bob": "a"}, "c1"), [
            ["add", "user", "eve", "account=ops", "cluster=c1"],
            ["modify", "user", "where", "name=eve", "cluster=c1", "set", "defaultaccount=ops"],
        ])  # fmt: skip


class EntityNames(unittest.TestCase):
    """An account's or a QoS's name reaches sacctmgr as an argument: lowered, split at a
    comma, a keyword when bare (conformance/slurm.yml sacctmgr-entity-names)."""

    def test_a_name_sacctmgr_would_not_keep_is_refused_where_it_is_written(self):
        for spec, where in (
            ({"accounts": {"a,b": {}}}, "accounts: 'a,b'"),
            ({"accounts": {"a b": {}}}, "accounts: 'a b'"),
            ({"accounts": {"where": {}}}, "accounts: 'where'"),
            ({"accounts": {"Lab": {}}}, "accounts: 'Lab'"),
            ({"accounts": {"lab\n": {}}}, r"accounts: 'lab\\n'"),
            ({"qos": {False: {}}}, "qos: False .*YAML read it as bool"),
            ({"qos": {"low": {}, "high": {"preempt": ["low", "-x"]}}}, "qos.high.preempt: '-x'"),
            ({"qos": {"set": {}}}, "qos: 'set'"),
            ({"accounts": {"a": {"default_qos": "a=b"}}}, "accounts.a.default_qos: 'a=b'"),
            ({"accounts": {"a": {"qos": ["low,high"]}}}, "accounts.a.qos: 'low,high'"),
            ({"accounts": {"a": {"parent": "[x]"}}}, "accounts.a.parent: '\\[x\\]'"),
            ({"accounts": {"a": {"members": [{"user": "u", "default_qos": "Hi"}]}}},
             "accounts.a.members.default_qos: 'Hi'"),
            ({"accounts": {"a": {}}, "users": {"u": {"accounts": {"a": {}, "b c": {}}}}}, "users.u.accounts: 'b c'"),
            ({"accounts": {"a": {}}, "users": {"u": {"accounts": {"a": {}}, "default_account": True}}},
             "users.u.default_account: True"),
        ):  # fmt: skip
            with self.subTest(where=where), self.assertRaisesRegex(ValueError, where):
                spec_utils.check_top(spec)

    def test_the_names_a_site_uses_pass(self):
        spec = {"qos": {"normal": {}, "high_a": {"preempt": ["low"]}, "low": {}},
                "accounts": {"lab-1": {"qos": ["low"], "default_qos": "low"}, "a.b": {"parent": "lab-1"}},
                "users": {"u": {"accounts": {"a.b": {}}}}}  # fmt: skip
        spec_utils.check_top(spec)
        self.assertEqual(spec_utils.name_problem("root"), "")


class Module(unittest.TestCase):
    """The module run as Ansible runs it (tests/lib/in_tree.py)."""

    def run_module(self, **args):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump({"ANSIBLE_MODULE_ARGS": args}, f)
            f.flush()
            done = subprocess.run(
                [sys.executable, str(ROOT / "tests/lib/in_tree.py"),
                 str(ROOT / "roles/slurm/library/slurm_accounting.py"), f.name],
                capture_output=True, text=True,
            )  # fmt: skip
        return json.loads(done.stdout or "{}"), done

    def test_any_error_is_a_failure_with_its_message(self):
        """members: 5 raised a TypeError past main(): a traceback, no message."""
        got, done = self.run_module(
            spec={"accounts": {"a": {"members": 5}}}, cluster="c1", sacctmgr="/bin/false"
        )
        self.assertTrue(got.get("failed"), done.stderr)
        self.assertRegex(got["msg"], "^TypeError: ")

    def test_a_bad_name_fails_before_sacctmgr_runs(self):
        got, done = self.run_module(spec={"accounts": {"a,b": {}}}, cluster="c1", sacctmgr="/bin/false")
        self.assertTrue(got.get("failed"), done.stderr)
        self.assertIn("accounts: 'a,b' is not an account or QoS name", got["msg"])


class UserNames(unittest.TestCase):
    """slurmdbd lowers a user name unless PreserveCaseUser (sacctmgr(1) "user")."""

    def spec(self, *members):
        return {"accounts": {"a": {"members": list(members)}}}

    def test_upper_case_needs_preserve_case_user(self):
        self.assertEqual(acct.user_name_problems(self.spec("a.b", "1ab", "Ab"), True), [])
        self.assertEqual(acct.user_name_problems(self.spec("a.b", "1ab"), False), [])
        self.assertEqual(
            acct.user_name_problems(self.spec("Ab"), False),
            ["Ab: slurmdbd stores user names in lower case, and ab is no login;"
             " set Parameters=PreserveCaseUser in slurmdbd.conf (slurm_dbd_conf)"],
        )  # fmt: skip

    def test_names_equal_but_for_case_are_one_user(self):
        self.assertEqual(
            acct.user_name_problems(self.spec("ab", "Ab"), True),
            ["ab and Ab differ only in case: one user in Slurm's accounting"],
        )

    def test_a_name_yaml_read_as_something_else_is_named(self):
        self.assertEqual(
            acct.user_name_problems(self.spec(False), True),
            ["False is not a user name: YAML read it as bool; quote it"],
        )


class Ended(Exception):
    pass


class Database:
    """A module run against made-up sacctmgr, scontrol and squeue answers: HOLDERS the
    associations (cluster, account, user, qos, default), REGISTERED the clusters with a
    controller, RECORDS and JOBS what scontrol and squeue say of one."""

    def __init__(
        self, holders, registered=("c1",), clusters=("c1",), records=None, jobs=None, check=False, **params
    ):
        self.holders, self.registered, self.clusters = list(holders), registered, clusters
        self.records, self.jobs, self.check_mode = records or {}, jobs or {}, check
        self.ran, self.warned, self.result = [], [], {}
        spec = {"qos": {"low": {}, "part": {}}, "accounts": {"root": {"qos": ["low"], "default_qos": "low"}}}
        self.params = {"spec": spec, "cluster": "c1", "sacctmgr": "sacctmgr", "prune": True, "new_qos_only": False,
                       "revoke": [], "priority_weights": {}, "priority_flags": [], "preempted_grace_time": None,
                       "accounting_storage_tres": None, "preserve_case_user": True, "enforce": None, "preempt_type": "", "removal_limit": 0.25,
                       "clusters": list(clusters), "retired_clusters": [], "conf_qos": ["part"], **params}  # fmt: skip

    def warn(self, text):
        self.warned.append(text)

    def exit_json(self, **result):
        self.result = result
        raise Ended

    def fail_json(self, msg, **result):
        self.result = {"failed": True, "msg": msg, **result}
        raise Ended

    def run(self, _module, argv):
        tool, args = argv[0], argv[1:]
        if args[:1] == ["-i"]:
            self.ran.append(args[1:])
            if args[1:3] == ["modify", "account"]:
                self.holders = [
                    (c, a, u, "low", "low") if c == "c1" else (c, a, u, q, d)
                    for c, a, u, q, d in self.holders
                ]
            return 0, "", ""
        if tool in ("scontrol", "squeue"):
            name = args[1] if args[0] == "-M" else "c1"
            if tool == "scontrol" and args[-1] == "reservation":
                return 0, "", ""
            said = (self.records if tool == "scontrol" else self.jobs).get(name, "")
            return (1, "", "cannot reach it") if said is None else (0, said, "")
        kind, given = args[2], next((a[7:] for a in args if a.startswith("format=")), "")
        if kind == "qos":
            return 0, psv(given, [{"name": n} for n in ("low", "normal", "part")]), ""
        if kind == "cluster":
            every = dict.fromkeys([*(h[0] for h in self.holders), *self.registered])
            return 0, "\n".join(f"{c}|{'10.0.0.1' if c in self.registered else ''}" for c in every), ""
        if kind == "assoc":
            columns = ("cluster", "account", "user", "qos", "defaultqos")
            found = [dict(zip(columns, h)) for h in self.holders]
            if any(a.startswith("cluster=") for a in args):
                found = [
                    {**h, "QOS": h["qos"], "DefaultQOS": h["defaultqos"]}
                    for h in found
                    if h["cluster"] == "c1"
                ]
            return 0, psv(given, found), ""
        return 0, "root|default root account|root" if kind == "account" else "", ""

    def converge(self):
        with mock.patch.object(acct.deepops_command, "run", self.run), self.end():
            acct.converge(self)
        return self

    end = staticmethod(lambda: contextlib.suppress(Ended))


ROOTS = [("c1", "root", "", "normal", ""), ("c1", "root", "root", "normal", "")]
GONE = ["delete", "qos", "where", "name=normal"]


class UndeclaredQos(unittest.TestCase):
    """Two sites showed people a QoS `normal` that only root's associations held.
    A QoS is every cluster's of the database, and slurmdbd deletes one under a partition or
    another cluster's associations without a word."""

    def test_it_goes_last_once_nothing_holds_it(self):
        done = Database(ROOTS).converge()
        self.assertEqual(done.ran[-1], GONE)
        self.assertEqual((done.result["kept"], done.warned), ({}, []))

    def test_roots_own_association_is_given_its_accounts_qos_first(self):
        """26.05.6 and 26.11.1 refuse the account a default its member root may not use, where
        root has a QoS list of its own; the spec need not list root as a member."""
        ran = Database(ROOTS).converge().ran
        self.assertEqual(ran[0], ["modify", "user", "where", "name=root", "account=root", "cluster=c1",
                                  "set", "qos=low", "defaultqos=low"])  # fmt: skip
        self.assertEqual(ran[1][:4], ["modify", "account", "where", "name=root"])

    def test_the_preview_shows_the_same_and_changes_nothing(self):
        shown = Database(ROOTS, check=True).converge()
        self.assertEqual(shown.ran, [])
        self.assertIn("sacctmgr -i delete qos where name=normal", shown.result["commands"])

    def test_what_still_needs_it_keeps_it_and_is_named(self):
        other = ("c2", "root", "root", "normal", "")
        for how, why in (
            ({"holders": [*ROOTS, other], "registered": ("c1", "c2")}, "held by root in root on cluster c2"),
            ({"holders": [*ROOTS, other], "clusters": ("c1", "c2")}, "held by root in root on cluster c2"),
            (
                {"records": {"c1": "PartitionName=p1 AllowQos=ALL QoS=normal"}},
                "named by partition p1 on cluster c1",
            ),
            (
                {"records": {"c1": "PartitionName=p1 AllowQos=low,normal"}},
                "named by partition p1 on cluster c1",
            ),
            (
                {"records": {"c1": "ReservationName=r Users=x QOS=-normal"}},
                "named by reservation r on cluster c1",
            ),
            ({"jobs": {"c1": "low 1\nnormal 7\nnormal 8"}}, "used by the jobs 7, 8 on cluster c1"),
            ({"registered": ("c1", "c2"), "jobs": {"c2": "normal 9"}}, "used by the jobs 9 on cluster c2"),
            (
                {"registered": ("c1", "c2"), "jobs": {"c2": None}},
                "cluster c2 does not answer: cannot reach it",
            ),
        ):
            for check in (False, True):
                with self.subTest(why=why, check=check):
                    kept = Database(**{"holders": ROOTS, **how}, check=check).converge()
                    self.assertNotIn(GONE, kept.ran)
                    self.assertEqual(kept.result["kept"], {"normal": why})
                    self.assertIn(f"kept for now: QoS normal, {why}", kept.result["diff"]["prepared"])

    def test_a_cluster_that_is_no_more_keeps_nothing(self):
        done = Database([*ROOTS, ("old", "root", "", "normal", "")]).converge()
        self.assertEqual(done.ran[-1], GONE)
        self.assertEqual(done.result["unmanaged"]["clusters"], ["old"])

    def test_without_prune_it_is_reported_alone(self):
        left = Database(ROOTS, prune=False).converge()
        self.assertNotIn(GONE, left.ran)
        self.assertEqual(left.result["unmanaged"]["qos"], ["normal"])

    def test_one_declared_for_a_partition_alone_stays(self):
        """No association holds a partition's own QoS and no job names it."""
        self.assertNotIn(["delete", "qos", "where", "name=part"], Database(ROOTS).converge().ran)

    def test_one_slurm_conf_names_has_to_be_declared(self):
        failed = Database(ROOTS, conf_qos=["part", "old"]).converge()
        self.assertIn("slurm.conf names the QoS old", failed.result["msg"])
        self.assertEqual(failed.ran, [])


class RetiredClusters(unittest.TestCase):
    def test_one_of_no_controller_goes_with_its_associations(self):
        old = [*ROOTS, ("old", "root", "", "normal", "")]
        done = Database(old, retired_clusters=["old", "never-there"]).converge()
        self.assertIn(["delete", "cluster", "where", "name=old"], done.ran)
        self.assertEqual(len([c for c in done.ran if c[1] == "cluster"]), 1)
        self.assertEqual(done.result["unmanaged"]["clusters"], [])

    def test_one_that_runs_or_is_the_sites_is_refused(self):
        for clusters, registered, why in (
            (("c1", "c2"), ("c1",), "one of the site's"),
            (("c1",), ("c1", "c2"), "a controller registered"),
        ):
            with self.subTest(why=why):
                failed = Database(ROOTS, registered, clusters, retired_clusters=["C2"]).converge()
                self.assertIn(why, failed.result["msg"])
                self.assertEqual(failed.ran, [])


class JobWithoutQos(unittest.TestCase):
    """slurmctld gives a job that names none its association's default, which accounts inherit
    from root; with none at all, `normal`."""

    def problems(self, **accounts):
        spec = {"qos": {"low": {}, "high": {}}, "accounts": accounts}
        return spec_utils.default_qos_problems(spec)

    def test_a_spec_without_normal_says_what_root_runs_on(self):
        self.assertIn("accounts.root", self.problems()[0])
        self.assertIn("accounts.root", self.problems(root={"qos": ["low"]})[0])
        self.assertEqual(self.problems(root={"qos": ["low"], "default_qos": "low"}), [])
        self.assertEqual(spec_utils.default_qos_problems({"qos": {"normal": {}, "low": {}}}), [])
        self.assertEqual(spec_utils.default_qos_problems({}), [])

    def test_each_association_may_use_what_it_falls_to(self):
        root = {"qos": ["low"], "default_qos": "low"}
        for lab, said in (
            ({"qos": ["low", "high"]}, None),
            ({"qos": ["high"], "default_qos": "high"}, None),
            ({"parent": "root"}, None),
            ({"qos": ["high"]}, "account lab: a job without a QoS would run on low"),
            ({"qos": ["high"], "default_qos": "low"}, "account lab: a job without a QoS would run on low"),
            (
                {"qos": ["low"], "members": [{"user": "kim", "qos": ["high"], "default_qos": "low"}]},
                "kim@lab",
            ),
        ):
            with self.subTest(lab=lab):
                found = self.problems(root=root, lab=lab)
                self.assertEqual(len(found), 1 if said else 0, found)
                self.assertIn(said or "", "".join(found))


if __name__ == "__main__":
    unittest.main()
