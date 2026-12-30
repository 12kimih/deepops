//! Written by `tools/shared_tables.py` from the Python package's cli. Never edited by hand.

/// The shell command that lists each kind of value, for completion.
pub const COMPLETERS: &[(&str, &str)] = &[
    ("partitions", "timeout 3 sinfo -h -o %R 2>/dev/null | grep -v '[.]cpu[0-9]*$'"),
    ("nodes", "timeout 3 sinfo -h -N -o %N 2>/dev/null"),
    ("users", "timeout 3 squeue -a -h -o %u 2>/dev/null | sort -u"),
    ("flavours", "printf '%s\\n' mocha macchiato frappe latte"),
    ("color", "printf '%s\\n' auto always never"),
];

/// The site fact that says a cluster runs a feature.
pub const FEATURES: &[(&str, &str)] = &[
    ("scratch", "scratch_root"),
    ("shared", "shared_root"),
    ("folders", "folders_weighed"),
    ("io_share", "io_share_measured"),
];
