//! Data someone already has in their home, as it was published, made shared data without a
//! second download ([`crate::shared_data`], adopt and verify).
//!
//! The manifest (`scripts/deepops/data_manifest.py`) lists what was published, each file with the
//! strongest proof its publisher gives, so a file proves itself against the publisher,
//! whoever carried it here.
//!
//! The source is a person's: every directory is opened as itself, never through a link, and a
//! file is judged by the descriptor it was opened with and found again under the same number
//! after the rename, so nothing they do meanwhile moves anything else.

mod manifest;
mod proof;
mod trees;
mod zip;

pub(crate) use manifest::Manifest;
pub use proof::part_sizes;
pub(crate) use proof::{Pace, VERIFY_RATE, verify};
pub(crate) use trees::{Request, Taken, Writer, account_of, adopt, survey};
