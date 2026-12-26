//! The rules people meet, each measured for one person by its enforcer's own code, and the
//! commands that show them.

pub mod action_usage;
pub mod banner;
pub mod disk_report;
pub mod disk_usage;
pub mod gpu_usage;
pub mod idle;
pub mod io_load;
pub mod io_report;
pub mod login_usage;
pub mod person_alerts;
pub mod qos;
pub mod rules;
pub mod ssh_rate;
pub mod submit_holds;
pub mod submit_usage;
pub mod usage;
pub mod user_quota;

use ct_cli::Program;

/// The programs of this crate.
#[rustfmt::skip]
pub const PROGRAMS: &[Program] = &[
    Program { name: "banner", main: banner::main },
    Program { name: "qos", main: qos::main },
    Program { name: "ssh_rate", main: ssh_rate::main },
    Program { name: "submit_holds", main: submit_holds::main },
    Program { name: "usage", main: usage::main },
];
