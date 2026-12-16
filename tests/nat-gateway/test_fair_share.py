"""nat_gateway's sharing of the line (templates/nat-gateway-fair-share.service.j2): the unit's
own commands, run in a network namespace with two nodes behind the gateway. A node alone
takes the whole line; two share it equally however many connections each opens."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jinja2

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402

TEMPLATE = HERE.parents[1] / "roles/nat_gateway/templates/nat-gateway-fair-share.service.j2"
MBIT = 190
# The connections of the node that opens many, beside one that opens a single one.
FLOWS = 8


def runnable():
    """Whether this host lets a user make a namespace with the queues the unit asks for."""
    if not all(map(shutil.which, ("unshare", "ip", "nft"))) or not Path("/usr/sbin/tc").exists():
        return False
    probe = "ip link add probe0 type dummy && /usr/sbin/tc qdisc add dev probe0 root cake && ip link add probe1 type ifb && nft list tables"
    return subprocess.run(["unshare", "-rnm", "sh", "-c", probe], capture_output=True).returncode == 0


class FairShare(unittest.TestCase):
    @unittest.skipUnless(runnable(), "no user namespace with CAKE and ifb here")
    def test_alone_a_node_takes_the_line_and_two_share_it_equally(self):
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.filters["comment"] = lambda text: f"# {text}"
        unit = env.from_string(TEMPLATE.read_text()).render(
            ansible_managed="test", nat_gateway_external_interface="ext0",
            nat_gateway_fair_share_mbit=MBIT, _nat_gateway_ifb="ifb-test")  # fmt: skip
        with tempfile.NamedTemporaryFile("w", suffix=".service") as f:
            f.write(unit)
            f.flush()
            run = subprocess.run(
                ["unshare", "-rnm", "sh", HERE / "fair_share.sh", HERE / "traffic.py", f.name, str(FLOWS)],
                capture_output=True, text=True, timeout=bounds.CHILD,
                env={"PATH": f"{Path(sys.executable).parent}:{host_guard.path('/usr/sbin:/usr/bin')}"},)  # fmt: skip
        moved = {tuple(w[:2]): float(w[2]) for w in map(str.split, run.stdout.splitlines()) if len(w) == 3}
        for way in ("download", "upload"):
            with self.subTest(way, err=run.stderr):
                self.assertGreater(moved[way, "alone"], 0.8 * MBIT)
                self.assertLess(moved[way, "alone"], 1.1 * MBIT)
                # Shared by node the ratio is 1, by connection, as without the unit, FLOWS:
                # it is judged by which of the two it is nearer to (their geometric mean
                # between), as a busy host moves what real traffic measures either way.
                self.assertLess(moved[way, "many"] / moved[way, "one"], FLOWS**0.5)


if __name__ == "__main__":
    unittest.main()
