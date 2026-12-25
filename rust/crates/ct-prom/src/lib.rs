//! Prometheus: the text format `node_exporter` reads, its HTTP API, and the live figures of GPUs.

pub mod api;
pub mod live;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;
pub mod textfile;

pub use api::Prometheus;
