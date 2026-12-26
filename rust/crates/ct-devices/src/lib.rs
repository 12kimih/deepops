//! Exporters and settings of disks, GPUs, power and services.

mod accounts;
mod bmc_reachability;
mod clock;
mod cpu_list;
mod cpus;
mod dcgm_diag;
mod declared;
mod fs_usage;
mod glob;
mod gres_topology;
mod io_fairness;
mod io_usage;
mod journald;
mod log_search;
mod log_server;
mod login_reserve;
mod metrics;
mod nfsd_usage;
mod pin_watch;
mod power_policy;
mod probe;
mod raid_metrics;
mod raid_policy;
mod said;
mod service_budget;
mod storcli;
mod sysfs;
mod systemctl;
mod tls_expiry;
mod tmpfiles_age;
mod user_path_check;
mod values;

use ct_cli::Program;

/// The programs of this crate.
pub const PROGRAMS: &[Program] = &[
    Program {
        name: "bmc_reachability",
        main: |words| bmc_reachability::main(&words),
    },
    Program {
        name: "cpus",
        main: |words| cpus::main(&words),
    },
    Program {
        name: "dcgm_diag",
        main: |words| dcgm_diag::main(&words),
    },
    Program {
        name: "fs_usage",
        main: |words| fs_usage::main(&words),
    },
    Program {
        name: "gres_topology",
        main: |words| gres_topology::main(&words),
    },
    Program {
        name: "io_fairness",
        main: |words| io_fairness::main(&words),
    },
    Program {
        name: "io_usage",
        main: |words| io_usage::main(&words),
    },
    Program {
        name: "journald",
        main: |words| journald::main(&words),
    },
    Program {
        name: "log_search",
        main: |words| log_search::main(&words),
    },
    Program {
        name: "login_reserve",
        main: |words| login_reserve::main(&words),
    },
    Program {
        name: "metrics",
        main: |words| metrics::main(&words),
    },
    Program {
        name: "nfsd_usage",
        main: |words| nfsd_usage::main(&words),
    },
    Program {
        name: "pin_watch",
        main: |words| pin_watch::main(&words),
    },
    Program {
        name: "power_policy",
        main: |words| power_policy::main(&words),
    },
    Program {
        name: "raid_metrics",
        main: |words| raid_metrics::main(&words),
    },
    Program {
        name: "raid_policy",
        main: |words| raid_policy::main(&words),
    },
    Program {
        name: "service_budget",
        main: |words| service_budget::main(&words),
    },
    Program {
        name: "tls_expiry",
        main: |words| tls_expiry::main(&words),
    },
    Program {
        name: "user_path_check",
        main: |words| user_path_check::main(&words),
    },
];
