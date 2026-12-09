"""Alertmanager: what roles/alertmanager checks of its configuration and of a reload.

    config_text | alertmanager_repeat_seconds   -> [seconds], every route's repeat_interval
    metrics_text | alertmanager_reload_state(before) -> "taken", "refused" or "not yet"
    metrics_text | alertmanager_last_load            -> the last good load's time, 0 for none

A route without repeat_interval takes its parent's; the root's default is 4h
(configuration.md, <route>). The reload state reads Alertmanager's own gauges
(config/coordinator.go): alertmanager_config_last_reload_successful (0 after a refused
load, which leaves the previous configuration running) and
alertmanager_config_last_reload_success_timestamp_seconds (the last load that worked):
"taken" once a load later than BEFORE (alertmanager_last_load read before the ask)
worked. Both read Alertmanager's clock, never the controller's.
"""

import re

import yaml

ROOT_REPEAT = "4h"
# Prometheus' duration units (configuration.md, <duration>), Alertmanager's too.
UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


def duration(text):
    """A Prometheus duration (1d12h, 30s, 500ms) in seconds, an int when whole: the one
    reading of one, for this filter, the docs' site facts and the rule tests. ValueError
    for anything else."""
    parts = re.findall(r"(\d+)(ms|[smhdwy])", str(text))
    if not parts or "".join(n + u for n, u in parts) != str(text):
        raise ValueError(f"not a duration: {text!r}")
    total = sum(int(n) * UNITS[u] for n, u in parts)
    return int(total) if float(total).is_integer() else total


def alertmanager_repeat_seconds(text):
    config = yaml.safe_load(text) or {}
    out = []

    def walk(route, inherited):
        repeat = duration(route.get("repeat_interval", inherited))
        out.append(repeat)
        for child in route.get("routes") or []:
            walk(child, route.get("repeat_interval", inherited))

    walk(config.get("route") or {}, ROOT_REPEAT)
    return out


def _gauge(text, name):
    match = re.search(rf"^{name} (\S+)$", str(text), re.M)
    return float(match.group(1)) if match else None


def alertmanager_last_load(text):
    return _gauge(text, "alertmanager_config_last_reload_success_timestamp_seconds") or 0


def alertmanager_reload_state(text, before):
    ok = _gauge(text, "alertmanager_config_last_reload_successful")
    if ok == 0:
        return "refused"
    if ok == 1 and alertmanager_last_load(text) > float(before):
        return "taken"
    return "not yet"


class FilterModule:
    def filters(self):
        return {
            "alertmanager_repeat_seconds": alertmanager_repeat_seconds,
            "alertmanager_reload_state": alertmanager_reload_state,
            "alertmanager_last_load": alertmanager_last_load,
        }
