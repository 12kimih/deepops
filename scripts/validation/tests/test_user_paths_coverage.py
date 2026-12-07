"""user_paths_coverage.py: the registry gate and the extraction of documented commands.
The Markdown and registry snippets below are written for the tests."""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import user_paths_coverage as cov  # noqa: E402
import validate_user_paths as vup  # noqa: E402

DOC = textwrap.dedent(
    """\
    # Page

    ```bash
    module avail                 # every module
    srun --cpus-per-task=4 \\
         --time=01:00:00 --pty bash -i
    PRE=$(sbatch --parsable prep.sbatch)
    HF_HUB_OFFLINE=1 hf download <model> --cache-dir "$SHARED_HF_HUB_CACHE"
    cd ~/x && enroot import -o a.sqsh docker://nvcr.io#nvidia/pytorch:<tag> | tee log
    #SBATCH --gres=gpu:<GPU type>:1
    on_term() {
    }
    ```

    ```text
    machine nvcr.io login $oauthtoken password <key>
    ```

    !!! note
        ```bash
        usage storage
        ```
    """
)


class Extraction(unittest.TestCase):
    def test_commands_of_shell_blocks(self):
        found = [c for _, c in cov.commands(DOC)]
        self.assertIn("module avail", found)
        self.assertIn("srun --cpus-per-task=4 --time=01:00:00 --pty bash -i", found, "continuation joined")
        self.assertIn("sbatch --parsable prep.sbatch", found, "an assignment of $( ) is its command")
        self.assertIn('hf download <x> --cache-dir "$SHARED_HF_HUB_CACHE"', found, "an env prefix goes")
        self.assertIn(
            "enroot import -o a.sqsh docker://nvcr.io#nvidia/pytorch:<x>", found, "split at && and |"
        )
        self.assertIn("#SBATCH --gres=gpu:<x>:1", found)
        self.assertIn("usage storage", found, "a block inside an admonition")
        self.assertNotIn(
            "machine nvcr.io login $oauthtoken password <x>", found, "text blocks are no commands"
        )

    def test_plumbing_and_syntax_need_no_step(self):
        for command in ("cd ~/x", "tee log", "on_term() {", "}", "( 20000 + 1 )", "echo hi"):
            self.assertTrue(cov.plumbing(command), command)
        self.assertFalse(cov.plumbing("module avail"))

    def test_uncovered_commands_are_named(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as f:
            f.write(DOC + "\n```bash\nfrobnicate --all\n```\n")
            f.flush()
            missing = [c for _, c in cov.uncovered(cov.doc_commands([f.name]), vup.STEPS, [])]
            self.assertIn("frobnicate --all", missing)
            self.assertNotIn("module avail", missing)
            allow = [{"command": r"frobnicate .*", "why": "a test"}]
            self.assertNotIn(
                "frobnicate --all",
                [c for _, c in cov.uncovered(cov.doc_commands([f.name]), vup.STEPS, allow)],
            )

    def test_an_allow_entry_needs_why(self):
        self.assertTrue(cov.allow_problems([{"command": "x"}]))
        self.assertFalse(cov.allow_problems([{"command": "x", "why": "y"}]))


class Registry(unittest.TestCase):
    def write(self, text):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        (root / "roles/deploy_defaults/vars").mkdir(parents=True)
        (root / "roles/deploy_defaults/vars/main.yml").write_text(textwrap.dedent(text))
        return root

    def test_every_entry_says_whether_users_use_it(self):
        root = self.write(
            """\
            deepops_component_registry:
              enroot: {rules: [], user: [step_a]}
              docker: {rules: []}
              gone: {retired: "why, since when"}
            deepops_managed_roles:
              slurm: {kind: permanent, playbook: x.yml, user: false}
              sshd: {kind: permanent, playbook: y.yml, user: []}
            """
        )
        problems = cov.registry_problems({"step_a": 1, "step_b": 1}, root)
        text = " ".join(problems)
        self.assertIn("docker: say whether users use it", text)
        self.assertIn("sshd: user is a non-empty list", text)
        self.assertIn("steps no component claims", text)
        self.assertIn("step_b", text)
        self.assertNotIn("gone", text)

    def test_a_step_the_suite_lacks_is_named(self):
        root = self.write(
            """\
            deepops_component_registry:
              enroot: {rules: [], user: [no_such_step]}
            deepops_managed_roles: {}
            """
        )
        self.assertIn("no step no_such_step", " ".join(cov.registry_problems({}, root)))

    def test_the_repository_registry_and_pages_pass(self):
        self.assertEqual(cov.main(["check"]), 0)

    def test_the_user_steps_map(self):
        steps = cov.user_steps()
        self.assertIn("enroot_import", steps["enroot"])
        self.assertIn("cuda_default_vs_driver", steps["cuda_toolkit"])


class Record(unittest.TestCase):
    def test_a_component_is_proven_when_every_step_of_it_that_ran_passed(self):
        import user_paths_record as rec

        results = {
            "enroot_import": {"status": "pass", "tier": "local"},
            "enroot_version": {"status": "pass", "tier": "local"},
            "enroot_create": {"status": "skip", "tier": "local"},
            "cuda_compile": {"status": "fail", "tier": "local"},
        }
        proved = rec.proved(results)
        self.assertEqual(proved["enroot"], "partial", "enroot_create skipped, job_enroot did not run")
        self.assertEqual(proved["cuda_toolkit"], "failed")
        self.assertNotIn("openmpi", proved, "a component whose steps did not run is left out")
        operator = {s: {"status": "pass"} for s in cov.user_steps()["sshd"]}
        operator["job_ssh_refused"] = {"status": "skip"}
        self.assertEqual(rec.proved(operator)["sshd"], "partial", "a skipped SSH step proves nothing")
        every = {s: {"status": "pass"} for s in cov.user_steps()["openmpi"]}
        self.assertEqual(rec.proved(every)["openmpi"], "proven")

    def test_the_record_keeps_the_sources_of_what_it_proved(self):
        import user_paths_record as rec

        sources = rec.deployed_sources(
            [
                {"metric": {"component": "enroot", "source": "aa", "host": "n1"}},
                {"metric": {"component": "enroot", "source": "aa", "host": "n2"}},
                {"metric": {"component": "cuda_toolkit", "source": "bb", "host": "n1"}},
            ]
        )
        result = {"tiers": ["local"], "at": 1700000000, "checks": [{"tier": "local", "status": "fail"}]}
        passed = {s: {"status": "pass"} for s in cov.user_steps()["enroot"]}
        r = rec.record(result, {**passed, "cuda_compile": {"status": "fail"}}, sources)
        self.assertEqual(r["sources"], {"enroot": ["aa"]})
        text = rec.textfile(r)
        self.assertIn('deepops_user_paths_proven_source_info{component="enroot",source="aa"} 1', text)
        self.assertIn('deepops_user_paths_failed_steps{tier="local"} 1', text)
        self.assertNotIn("bb", text)


if __name__ == "__main__":
    unittest.main()
