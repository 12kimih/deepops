//! The usage bill, the energy ledger, the reports and the records kept.

pub mod accounting;
pub mod days;
pub mod energy_ledger;
mod figures;
pub mod fs_rule;
mod html;
pub mod ladder;
pub mod record_archive;
pub mod site_usage;
pub mod status_mail;
mod strict;
pub mod usage_bill;
pub mod usage_report;
pub mod words;
pub mod xlsx;
mod zip;

use ct_cli::Program;

/// The programs of this crate.
#[rustfmt::skip]
pub const PROGRAMS: &[Program] = &[
    Program { name: "energy_ledger", main: energy_ledger::main },
    Program { name: "record_archive", main: record_archive::main },
    Program { name: "status_mail", main: status_mail::main },
    Program { name: "usage_report", main: usage_report::main },
];
