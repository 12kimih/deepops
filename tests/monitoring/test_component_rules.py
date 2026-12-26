"""What the rules count as behind (rules/os-updates.yml): a hold is of the hosts that give it,
what waits for a host's hardware is never deployed until its playbook looked there, and what
a host's platform has no role for yet is nothing to deploy."""

import json
import tempfile
import unittest
from pathlib import Path

import promtool_runner
import yaml

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "roles/prometheus/files/rules/os-updates.yml"
RECORD = "deepops:component_pending:info"


def expected(kind, host, component, **labels):
    more = "".join(f',{k}="{v}"' for k, v in labels.items())
    return f'deepops_component_{kind}{{host="m",for_host="{host}",component="{component}"{more}}}'


def deployed(host, component, source="old"):
    return f'os_updates_component_source_info{{host="{host}",component="{component}",source="{source}"}}'


class Behind(unittest.TestCase):
    def ask(self, series, wanted):
        """Each of WANTED ({record: {(host, component[, reason])}}) is all that record holds."""
        exprs = []
        for record, rows in wanted.items():
            samples = []
            for host, component, *reason in rows:
                labels = {"host": host, "component": component, **({"reason": reason[0]} if reason else {})}
                text = ",".join(f'{k}="{v}"' for k, v in labels.items())
                samples.append({"labels": f'{record}{{{text}}}', "value": 1})  # fmt: skip
            exprs.append({"expr": record, "eval_time": "10m", "exp_samples": samples})
        test = {
            "rule_files": [str(RULES)],
            "evaluation_interval": "1m",
            "tests": [{
                "interval": "1m",
                "input_series": [{"series": s, "values": "1x20"} for s in series],
                "promql_expr_test": exprs,
            }],
        }  # fmt: skip
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "tests.yml")
            path.write_text(json.dumps(test))
            done = promtool_runner.run(["test", "rules", str(path)], cwd=tmp)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_one_clusters_hold_leaves_the_others_behind(self):
        series = [expected("held_info", "a1", "slurm", reason="window")]
        for host in ("a1", "b1"):
            series += [deployed(host, "slurm"), expected("expected_source_info", host, "slurm", source="new")]
        self.ask(series, {RECORD: {("b1", "slurm", "older")}})

    def test_what_waits_for_the_hardware_is_never_deployed_until_looked_for(self):
        series = [
            expected("expected_state_info", h, "dcgm_exporter", state="if-hardware") for h in ("n1", "n2")
        ]
        series += [deployed("n1", "sshd"), deployed("n2", "dcgm_exporter")]
        self.ask(series, {RECORD: {("n1", "dcgm_exporter", "never")}})

    def test_a_host_without_the_hardware_is_not_behind_while_what_it_was_looked_at_with_stands(self):
        def looked(host, source):
            return f'os_updates_component_looked_info{{host="{host}",component="dcgm_exporter",source="{source}"}}'

        hosts = ("same", "moved", "unlooked", "gpu_since")
        series = [expected("expected_state_info", h, "dcgm_exporter", state="if-hardware") for h in hosts]
        series += [expected("expected_source_info", h, "dcgm_exporter", source="new") for h in hosts]
        # gpu_since: the host names its note no more (os-updates-metrics)
        series += [deployed(h, "sshd") for h in hosts] + [looked("same", "new"), looked("moved", "old")]
        behind = {(h, "dcgm_exporter", "never") for h in ("moved", "unlooked", "gpu_since")}
        self.ask(series, {RECORD: behind})

    def test_what_is_not_ported_to_the_hosts_platform_is_nothing_to_deploy(self):
        table = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]
        series, unported, never = [], set(), set()
        for i, (key, entry) in enumerate(table.items()):
            host, facts = f"h{i}", entry["facts"]
            release = facts.get("distribution_version") or facts["distribution_major_version"] + ".6"
            series += [
                f'node_os_info{{host="{host}",id="{facts["distribution"].lower()}",version_id="{release}"}}',
                deployed(host, "sshd"),
                expected("expected_state_info", host, "new_one", state="present"),
                expected("expected_state_info", host, "ported", state="present"),
                f'deepops_component_unported_info{{host="m",platform="{key}",component="new_one"}}',
            ]
            unported.add((host, "new_one"))
            never.add((host, "ported", "never"))
        self.ask(series, {"deepops:component_unported:info": unported, RECORD: never})


if __name__ == "__main__":
    unittest.main()
