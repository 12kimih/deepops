//! State machines that drain, reboot and back up.

mod backup;
mod bans;
mod base64;
mod diagnosis;
mod directory;
mod ended;
mod folders;
mod lease;
mod mirror;
mod recovery;
mod replication;
mod rolling;
mod sets;
mod shadow;
mod share;
mod stamp;
mod window;

use ct_cli::Program;

/// The programs of this crate.
pub const PROGRAMS: &[Program] = &[
    Program {
        name: "bans",
        main: bans::main,
    },
    Program {
        name: "failover_lease",
        main: lease::main,
    },
    Program {
        name: "gpu_diag_idle",
        main: diagnosis::main,
    },
    Program {
        name: "ldap_backup",
        main: directory::main,
    },
    Program {
        name: "ldap_replication",
        main: replication::main,
    },
    Program {
        name: "maintenance_window",
        main: window::main,
    },
    Program {
        name: "node_recovery",
        main: recovery::main,
    },
    Program {
        name: "package_mirror",
        main: mirror::main,
    },
    Program {
        name: "rolling_updates",
        main: rolling::main,
    },
    Program {
        name: "shadow_mirror",
        main: shadow::main,
    },
    Program {
        name: "slurm_backup",
        main: backup::main,
    },
    Program {
        name: "slurm_share",
        main: share::main,
    },
];
