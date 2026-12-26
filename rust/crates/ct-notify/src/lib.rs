//! What the cluster says in Slack and by mail, and what it keeps of it: the one client, the look of
//! every message, when a person is told, and each person's record of what the rules did.

pub mod actions;
mod alert_acknowledged;
pub mod alert_notices;
mod alertmanager;
mod base64;
pub mod cards;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod earlier_titles;
pub mod emoji;
mod job_notice;
pub mod mail;
pub mod notices;
mod random;
pub mod rich;
pub mod slack;
mod slack_apps;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;

use ct_cli::Program;

/// A time as Alertmanager and Prometheus write one, in seconds since 1970; None for what is none.
pub use alertmanager::unix as alert_time;

/// The programs of this crate.
pub const PROGRAMS: &[Program] = &[
    Program {
        name: "alert_acknowledged",
        main: alert_acknowledged::main,
    },
    Program {
        name: "alert_notices",
        main: alert_notices::main,
    },
    Program {
        name: "job_notice",
        main: job_notice::main,
    },
    Program {
        name: "slack_apps",
        main: slack_apps::main,
    },
];
