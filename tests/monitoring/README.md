# Monitoring checks

`test_alert_rules.py` runs `alert-rules*.test.yml` (`-long` by the hour, the others by the minute) through `promtool test rules`: synthetic
series against the shipped alert rules in `roles/prometheus/files/rules/`. Each case runs against the
rule files it reads (its alerts' files, and those recording the series they read, to any depth), and
one empty case per file loads every rule file. Add a case with
every new rule, and check each metric's meaning against the exporter's `# HELP` text (the
IPMI chassis fault states, for one, use 1 for "no fault").

Run without a cluster:

```sh
cd tests/monitoring && python3 -m unittest discover -s . -v
```

promtool comes from `$PROMTOOL`, else `promtool` on PATH, when it is the version of the
Prometheus image the role deploys (`prometheus_container`); else it is copied once out of
that image (docker), beside the clone's git objects (`scripts/deepops/image_tool.py`), so the checks use the deployed version (another version's
query engine answers differently). Without such a promtool or docker the tests are
skipped.

## GPU Nodes dashboard checks

The checks load `src/dashboards/gpu-nodes.json`, check every exporter
selector, and execute the variable queries and all panel expressions using
`promtool test rules`. Fixtures cover Kubernetes exporters at different IPs
(and non-default ports), Slurm hostname inventories with short OS hostnames,
and Slurm IP inventories. An unrelated node checks selection isolation.
No metrics server, Grafana instance, GPU, or cluster is needed.

On Kubernetes, the visible server variable uses the `kubernetes_node` label
provided by DeepOps's GPU scrape configuration. Hidden dependent variables
resolve GPU and node-exporter instances independently; node-exporter identity
comes from `node_uname_info.nodename`. On Slurm, GPU metrics without that label
keep the inventory-address fallback and default exporter ports.

These are static/query checks, not live Grafana confirmation. Existing Grafana
imports or Kubernetes dashboard ConfigMaps must be updated to use the new JSON;
the monitoring install script does not replace an existing dashboard ConfigMap.
