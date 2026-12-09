"""Alertmanager: what roles/alertmanager checks of its configuration (whether a reload
was taken: plugins/filter/config_reload.py, shared with Prometheus).

    config_text | alertmanager_repeat_seconds   -> [seconds], every route's repeat_interval

A route without repeat_interval takes its parent's; the root's default is 4h
(configuration.md, <route>).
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


class FilterModule:
    def filters(self):
        return {
            "alertmanager_repeat_seconds": alertmanager_repeat_seconds,
        }
