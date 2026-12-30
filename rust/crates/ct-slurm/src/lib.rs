//! Reading Slurm: the one place the cluster's tools talk to it, and its own words.

pub mod accounting;
pub mod acting;
pub mod cgroup;
pub mod gres;
pub mod gres_conf;
pub mod hosts;
pub mod jobs;
pub mod node_conf;
pub mod order;
pub mod placing;
pub mod pools;
pub mod read;
pub mod sizes;
pub mod states;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;
pub mod tres;

pub use read::{Error, Kind, Reply, Slurm};
