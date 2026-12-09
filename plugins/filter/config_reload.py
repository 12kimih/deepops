"""Whether a service took the configuration a SIGHUP asked it to load, by its own gauges.

    metrics_text | config_last_load(prefix)                -> the last good load's time, 0 for none
    metrics_text | config_reload_state(before, prefix)     -> "taken", "refused" or "not yet"

Prometheus (cmd/prometheus/main.go) and Alertmanager (config/coordinator.go) export the
same pair under their own prefix: <prefix>_config_last_reload_successful (0 after a
refused load, which leaves the previous configuration running) and
<prefix>_config_last_reload_success_timestamp_seconds (the last load that worked).
SIGHUP itself succeeds whether or not the file is taken. "taken" once a load later than
BEFORE (config_last_load read before the ask) worked. Both read the service's clock,
never the controller's, and its live /metrics: a query of its TSDB answers with the
value of the last scrape, from before the reload.
"""

import re


def _gauge(text, name):
    match = re.search(rf"^{re.escape(name)} (\S+)$", str(text), re.M)
    return float(match.group(1)) if match else None


def config_last_load(text, prefix):
    return _gauge(text, f"{prefix}_config_last_reload_success_timestamp_seconds") or 0


def config_reload_state(text, before, prefix):
    ok = _gauge(text, f"{prefix}_config_last_reload_successful")
    if ok == 0:
        return "refused"
    if ok == 1 and config_last_load(text, prefix) > float(before):
        return "taken"
    return "not yet"


class FilterModule:
    def filters(self):
        return {"config_last_load": config_last_load, "config_reload_state": config_reload_state}
