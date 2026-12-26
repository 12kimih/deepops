//! Quotas, the scratch space, shared data and the trees of people.

pub mod bot_serve;
pub mod disk_increase;
pub mod disk_quota;
mod fault;
mod names;
pub mod scratch_space;
pub mod storage_scale;

use ct_cli::Program;

/// The programs of this crate.
#[rustfmt::skip]
pub const PROGRAMS: &[Program] = &[
    Program { name: "bot_serve", main: bot_serve::main },
    Program { name: "disk_quota", main: disk_quota::main },
    Program { name: "scratch_space", main: scratch_space::main },
];
