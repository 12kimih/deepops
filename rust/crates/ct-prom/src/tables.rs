//! Written by `tools/shared_tables.py` from the Python package's gpu_live. Never edited by hand.

/// The query of each live figure of a GPU, in their order.
pub const SERIES: &[(&str, &str)] = &[
    ("busy", "host_device:dcgm_busy_ratio:max"),
    ("memory", "host_device:dcgm_fb_used_bytes:max"),
    ("capacity", "max by (host, gpu) (DCGM_FI_DEV_FB_CAPACITY_BYTES) * on (host, gpu) group_left (device) host_gpu:dcgm_slurm_device:info"),
    ("power", "host_device:dcgm_power_watts:max"),
    ("temperature", "max by (host, gpu) (DCGM_FI_DEV_GPU_TEMP_CELSIUS) * on (host, gpu) group_left (device) host_gpu:dcgm_slurm_device:info"),
    ("slowdown", "max by (host, gpu) (DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS) * on (host, gpu) group_left (device) host_gpu:dcgm_slurm_device:info"),
];

/// The query of the processes on GPUs in no job.
pub const OUTSIDE: &str = "host_evidence_gpu_process_bytes";

/// Seconds a view waits for its live figures.
pub const LIVE_TIMEOUT: u64 = 5;
