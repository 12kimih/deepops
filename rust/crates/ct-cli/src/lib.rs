//! Command lines for the cluster's commands, from one definition per command.
//!
//! A command lists its options once. From that list come the parser, the brief help (-h), the
//! full help (--help) and the bash completion, so the four can never disagree. The parser
//! takes and refuses what Python's argparse does, in its words.

mod command;
mod option;
mod parser;
pub mod plain;
mod run;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;

pub use command::{Command, Group, Program, Subcommand};
pub use option::{Args, Check, Opt, Said, Taken, Takes, Value};
pub use run::{own_arguments, run_main};
