"""The order in which GPU nodes fill (cluster_tools.node_fill): from slurm.conf's Weights and
what the nodes hold now, the Weight each should have."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "roles/cluster_tools_lib/files")]
from cluster_tools import node_fill, slurm  # noqa: E402

CONF = """# NodeName=old Weight=9
NodeName=DEFAULT Weight=3
NodeName=a[1-2] Gres=gpu:x:8 Weight=20  # Weight=7
nodename=b1 Gres=gpu:y:1 \\
    weight=10
NodeName=c1 CPUs=8
PartitionName=p Nodes=a[1-2] PriorityJobFactor=5
"""


def shown(name, weight, gpus, held):
    """One line of `scontrol -o show nodes`, a reason with spaces and an equals sign in it."""
    tres = lambda n: f"cpu=184,mem=503G,billing={n}" + (f",gres/gpu={n},gres/gpu:x={n}" if n else "")  # noqa: E731
    return (f"NodeName={name} Arch=x86_64 State=MIXED ThreadsPerCore=2 Weight={weight} Owner=N/A "
            f"CfgTRES={tres(gpus)} AllocTRES={tres(held) if held else ''} Reason=fan at 90 % rpm=0 [root@now]\n")  # fmt: skip


NOW = shown("a1", 20, 8, 2) + shown("a2", 20, 8, 5) + shown("b1", 10, 1, 1) + shown("c1", 3, 0, 0)


class NodeFill(unittest.TestCase):
    def test_the_sites_weights_are_read_as_slurm_reads_them(self):
        self.assertEqual(node_fill.base_weights(CONF), {"a1": 20, "a2": 20, "b1": 10, "c1": 3})
        self.assertEqual(node_fill.base_weights("NodeName=n1 CPUs=4\n"), {"n1": 1})

    def test_the_fullest_of_a_kind_comes_first_and_the_kinds_keep_their_order(self):
        nodes, base = node_fill.read_nodes(NOW), node_fill.base_weights(CONF)
        self.assertEqual(nodes["a2"], (20, 8, 5))
        want = node_fill.wanted(nodes, base)
        self.assertEqual(want, {"a1": 20 * 9 + 6, "a2": 20 * 9 + 3, "b1": 10 * 9, "c1": 3 * 9})
        # However full, no node passes one of a lower Weight of the site's.
        empty = node_fill.wanted({"near": (1, 8, 0), "far": (1, 8, 8)}, {"near": 1, "far": 2})
        self.assertLess(empty["near"], empty["far"])

    def look(self, text, *args):
        said, out = [], io.StringIO()

        def run(*cmd):
            said.append(cmd)
            return text if "show" in cmd else ""

        with tempfile.TemporaryDirectory() as d, mock.patch.object(slurm, "run", run):
            (Path(d) / "slurm.conf").write_text(CONF)
            with mock.patch.object(node_fill, "slurm_conf", lambda _: str(Path(d) / "slurm.conf")):
                with contextlib.redirect_stdout(out):
                    self.assertEqual(node_fill.main(["node-fill", *args]), 0)
        return [cmd[2:] for cmd in said if "update" in cmd], out.getvalue()

    def test_a_look_sets_only_what_differs(self):
        nodes = shown("a1", 186, 8, 2) + shown("a2", 186, 8, 5) + shown("b1", 90, 1, 1)
        self.assertEqual(self.look(nodes)[0], [("NodeName=a2", "Weight=183")])
        done = shown("a1", 183, 8, 5) + shown("a2", 183, 8, 5)
        self.assertEqual(self.look(done)[0], [])
        alike = shown("a1", 20, 8, 5) + shown("a2", 20, 8, 5)
        self.assertEqual(self.look(alike)[0], [("NodeName=a1,a2", "Weight=183")])

    def test_a_dry_run_sets_nothing(self):
        said, out = self.look(NOW, "--dry-run")
        self.assertEqual(said, [])
        self.assertIn("would give a2 Weight 183", out)

    def test_no_slurm_conf_is_said_with_its_status(self):
        with mock.patch.object(node_fill, "slurm_conf", lambda _: "/nonexistent/slurm.conf"):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(node_fill.main(["node-fill"]), 3)
        self.assertIn("/nonexistent/slurm.conf", err.getvalue())


if __name__ == "__main__":
    unittest.main()
