//! sq: the Slurm queue, who holds what, why jobs wait, and what each partition pool has left.
//!
//! Every section comes from one snapshot (three calls of the controller), so the tables always
//! agree with each other. The model is built from it once; the tables draw it, and --json
//! prints it, so a script reads the figures a person sees.

mod command;
mod draw;
mod filters;
mod gpus;
mod jobs;
mod model;
mod pools;
pub mod quota;
mod reasons;
mod resources;
mod run;
mod users;

pub use command::command;
use ct_cli::Program;

/// The programs of this crate.
pub const PROGRAMS: &[Program] = &[Program {
    name: "sq",
    main: run::main,
}];
