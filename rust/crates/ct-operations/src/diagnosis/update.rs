//! The diagnosis of a node once its monthly update has it back (the rolling updates): the node is
//! held from before its reboot, so no job lands on it between Slurm's resume and the diagnosis.

use std::cell::LazyCell;
use std::path::Path;

use ct_slurm::order::SiteOrder;
use ct_slurm::{Error, Kind, Slurm};
use ct_sys::exits::Failure;
use ct_text::number::{ceil, float};

use super::config::Config;
use super::node::Node;
use super::run::{self, release};
use super::state;

/// The diagnoses this host has, by their config.
pub(crate) struct Diagnoses(Config);

/// What a diagnosis said of a node.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Said {
    pub(crate) result: &'static str,
    /// The failed tests.
    pub(crate) failed: Vec<String>,
    pub(crate) why: String,
}

impl Said {
    pub(crate) fn error(why: &str) -> Self {
        Said {
            result: state::Outcome::Error.word(),
            failed: Vec::new(),
            why: why.to_owned(),
        }
    }

    /// Whether the node's GPUs failed, twice.
    pub(crate) fn failed(&self) -> bool {
        self.result == state::Outcome::Fail.word()
    }
}

/// Slurm's record of one node now; None when it no longer knows it.
fn read(node: &str, slurm: &Slurm) -> Result<Option<Node>, Error> {
    let mut found = slurm.load_some(Kind::Nodes, &[node])?.into_records();
    let own = found.find(|record| record.get("name").text() == node);
    Ok(own.map(|record| Node::of(&record, &LazyCell::new(SiteOrder::load))))
}

impl Diagnoses {
    /// None where the component is not deployed: no path, or no file there.
    pub(crate) fn load(path: &str) -> Result<Option<Self>, Failure> {
        if path.is_empty() || !Path::new(path).exists() {
            return Ok(None);
        }
        Config::load(path).map(|config| Some(Diagnoses(config)))
    }

    /// Holds a node whose jobs still run, so many seconds and two runs; whether it is held: a
    /// node without GPUs is not. A hold left from an earlier try goes first: Slurm keeps one a
    /// job is running in.
    pub(crate) fn hold(&self, node: &str, seconds: f64, slurm: &Slurm) -> Result<bool, Error> {
        if read(node, slurm)?.is_none_or(|node| node.gres.is_empty()) {
            return Ok(false);
        }
        let name = format!("ReservationName={}", self.reservation_of(node));
        // None is there, as it should be.
        drop(slurm.run(&["scontrol", "delete", &name]));
        let minutes = ceil((seconds + float(self.0.timeout.saturating_mul(2)) + 300.0) / 60.0);
        slurm.run(&[
            "scontrol",
            "create",
            "reservation",
            &name,
            &format!("Nodes={node}"),
            "StartTime=now",
            &format!("Duration={minutes}"),
            "Users=root",
            "Flags=MAINT,IGNORE_JOBS",
        ])?;
        Ok(true)
    }

    /// Diagnoses a node held since before its reboot, frees it, and keeps the record with the
    /// others.
    pub(crate) fn diagnose(&self, node: &str, slurm: &Slurm) -> Result<Said, Failure> {
        let own = self.reservation_of(node);
        let Some(found) = read(node, slurm)? else {
            release(&own, slurm);
            return Ok(Said::error("Slurm no longer knows the node"));
        };
        let done = run::diagnose(&found, &own, &self.0, slurm)?;
        state::note(&self.0, node, &done)?;
        Ok(Said {
            result: done.result.word(),
            failed: done.failed,
            why: done.why,
        })
    }

    pub(crate) fn free(&self, node: &str, slurm: &Slurm) {
        release(&self.reservation_of(node), slurm);
    }

    /// Of another name than a look's: it would take the hold for its own, and diagnose the node
    /// before its reboot.
    fn reservation_of(&self, node: &str) -> String {
        self.0.reservation_of(&format!("update-{node}"))
    }
}
