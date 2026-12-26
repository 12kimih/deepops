//! Backup sets: what a producer (the Slurm controller, the directory) writes of itself, copied
//! to each destination under the producer's own folder, kept for days and weeks, and read back.
//!
//! Each destination keeps so many dated directories and so many more taken on the weekly day
//! (`<path>/slurm/daily/<date>`, `<path>/slurm/weekly/<date>`): two producers given one path
//! never replace or prune each other's sets. A set is written under a hidden .partial name and
//! renamed when complete, so every dated directory is a whole set. A destination of another
//! account (an NFS export with `root_squash`) is written, listed, pruned and read back as it.

pub(crate) mod archive;
pub(crate) mod days;
pub(crate) mod delivery;
pub(crate) mod destination;
pub(crate) mod fetch;
mod mounts;
pub(crate) mod publish;
pub(crate) mod read;
pub(crate) mod run;
mod work;

use std::fs::File;
use std::path::Path;

use ct_sys::digest::{self, Algorithm};
use ct_sys::exits::Failure;
use ct_sys::proc::{Failed, How};

use crate::ended::words;

pub(crate) use work::{Temporary, locked};

/// The list of a set's checksums, in sha256sum's form.
pub(crate) const SUMS_FILE: &str = "SHA256SUMS";

/// Who writes the sets, and what tells its own from another's.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Producer {
    /// Its folder in a destination: the dated names alone cannot tell whose a set is.
    pub(crate) folder: &'static str,
    /// What its metrics begin with.
    pub(crate) prefix: &'static str,
    /// Every file name it writes, beside the checksums.
    pub(crate) files: &'static [&'static str],
}

/// A step of a backup or a restore test that failed. Each is reported, and none ends a run
/// without its metrics.
#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("{0}")]
    Program(#[from] Failed),
    #[error("{}", words(.0))]
    File(#[from] Failure),
    #[error("{0}")]
    Said(String),
}

impl Error {
    pub(crate) fn file(path: &Path, error: std::io::Error) -> Self {
        Error::File(Failure::file(path, error))
    }

    /// A dump that ended badly, by its name and its status: its own words are in the journal.
    pub(crate) fn dump(what: &str, failed: Failed) -> Self {
        match &failed.how {
            How::Ended(raw) => Error::Said(format!("{what} failed ({})", raw.status)),
            _ => failed.into(),
        }
    }
}

/// The SHA-256 of a file, as the list of a set has it.
pub(crate) fn sha256(path: &Path) -> Result<String, Error> {
    File::open(path)
        .and_then(|file| digest::hex_of(Algorithm::Sha256, file))
        .map_err(|error| Error::file(path, error))
}

/// The lines of the checksums of these files of a directory.
pub(crate) fn sums(directory: &Path, files: &[&str]) -> Result<String, Error> {
    files
        .iter()
        .map(|name| Ok(format!("{}  {name}\n", sha256(&directory.join(name))?)))
        .collect()
}
