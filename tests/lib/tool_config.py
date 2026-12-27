"""A tool's whole config (cluster_tools.<tool>.CONFIG_KEYS), for a test that names only the
settings it is about: every other key holds the empty value of its type, as its role writes
one that is off.

    whole(rules, {"warn_fraction": 0.9})
"""

# What roles/slurm_usage_report writes with nothing but the status report on: no rule, no notice
# kept. A test sets what it is about over it.
REPORT = {
    "channel": "", "notify_medium": "slack", "success_textfile": "", "dm_log_channel": "", "dm_metrics": "", "reports": ["hourly"],
    "io_mounts": [], "io_minutes": 15, "io_busy": 0.9, "io_cancel_after_hours": 0, "io_cancel_window_hours": 3,
    "io_login_host": "", "io_cancel_jobs": "enforce", "io_end_processes": "enforce",
    "fs_minutes": 15, "fs_cancel_jobs": "off", "fs_end_processes": "off",
    "gpu_per_node": "report", "unrunnable": "report", "idle_cancel": "report", "rejudged_textfile": "",
    "ssh_rate": False, "purge_told_textfile": "", "scratch_removed": {}, "bill": {},
    "sources": [], "disk_mounts": "/", "posts_with": "",
    "actions_file": "", "actions_textfile": "", "actions_days": 7,
}  # fmt: skip


def whole(tool, given):
    """Every key of TOOL's config, GIVEN over the empty values."""
    kinds = {k: v[0] if isinstance(v, tuple) else v for k, v in tool.CONFIG_KEYS.items()}
    return {**{k: kind() for k, kind in kinds.items()}, **given}


def rules_file(given=()):
    """The usage rules' file (cluster_tools.rules) of a cluster with Slurm that tells people,
    with GIVEN in it and every other part off."""
    from cluster_tools import rules

    return whole(
        rules, {"warn_fraction": 0.9, "notify_medium": "slack", "queued": {"on": True}, **dict(given)}
    )
