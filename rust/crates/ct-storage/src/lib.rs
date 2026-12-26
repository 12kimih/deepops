//! Quotas, the scratch space, shared data and the trees of people.

mod amount;
mod at_once;
pub mod bot_serve;
pub mod disk_increase;
pub mod disk_quota;
mod fault;
mod handles;
mod home_links;
pub mod logins;
pub mod move_to_owners;
mod names;
mod people_renumber;
pub mod private_dirs;
pub mod scratch_space;
pub mod shared_data;
pub mod shared_data_adopt;
pub mod storage_scale;

pub use fault::Error;

use ct_cli::Program;

/// The programs of this crate.
#[rustfmt::skip]
pub const PROGRAMS: &[Program] = &[
    Program { name: "bot_serve", main: bot_serve::main },
    Program { name: "disk_quota", main: disk_quota::main },
    Program { name: "home_links", main: home_links::main },
    Program { name: "move_to_owners", main: move_to_owners::main },
    Program { name: "people_renumber", main: people_renumber::main },
    Program { name: "private_dirs", main: private_dirs::main },
    Program { name: "scratch_space", main: scratch_space::main },
    Program { name: "shared_data", main: shared_data::main },
];
