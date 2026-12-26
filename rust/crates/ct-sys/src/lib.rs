//! The host a program runs on: exit statuses, processes, limits, files, accounts, time and output.

pub mod accounts;
mod at_once;
pub mod blockdev;
pub mod digest;
pub mod exits;
pub mod files;
pub mod kept;
pub mod limits;
pub mod mounts;
pub mod output;
pub mod proc;
pub mod procfs;
pub mod shares;
pub mod signals;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;
pub mod time;

pub use at_once::at_once;
