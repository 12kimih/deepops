//! What Slurm cannot know about this cluster: its facts, its rules file and the order it
//! lists things in.

pub mod config;
pub mod enforcement;
pub mod facts;
pub mod people;
pub mod rules;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;

pub use facts::Site;
