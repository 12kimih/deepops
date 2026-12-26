//! Which runs in Slurm's accounting were the administrators' maintenance. Every report that
//! counts usage leaves them out by this one rule and shows them on a line of their own, so that
//! its totals still add up.
//!
//! A run is maintenance when it ran in a maintenance reservation (one named in the settings, or
//! any with Slurm's MAINT flag, as slurmdbd keeps them), or in a partition that only root or the
//! administrators' groups may use.

use std::collections::BTreeSet;

use ct_slurm::{Error, Kind, Reply, Slurm};
use ct_text::Json;
use ct_text::text::{lines, partition, strip};

/// The reservation flag that marks maintenance (scontrol(1), Flags=MAINT).
const MAINT: &str = "MAINT";
/// A partition's flag that admits only root's jobs (slurm.conf(5), `RootOnly=YES`).
const ROOT_ONLY: &str = "ROOT_ONLY";

/// The reservations and partitions whose runs are maintenance.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Maintenance {
    pub reservations: BTreeSet<String>,
    pub partitions: BTreeSet<String>,
}

fn names(text: &str) -> impl Iterator<Item = &str> {
    text.split(',').map(strip).filter(|name| !name.is_empty())
}

/// The names of the reservations with the MAINT flag in what
/// `sacctmgr -nP show reservation format=name,flags` says.
fn flagged(text: &str) -> impl Iterator<Item = String> + '_ {
    lines(text).into_iter().filter_map(|line| {
        let (name, flags) = partition(line, "|");
        let name = strip(name);
        (!name.is_empty() && names(flags).any(|flag| flag == MAINT)).then(|| name.to_owned())
    })
}

/// The names of the partitions that only root or these groups may use.
pub fn of_administrators(partitions: &[Json], groups: &BTreeSet<String>) -> BTreeSet<String> {
    let theirs = |record: &&Json| {
        let allowed: Vec<&str> = names(record.dig(&["groups", "allowed"]).text()).collect();
        let flags = record.get("flags").items();
        flags.iter().any(|flag| flag.text() == ROOT_ONLY)
            || (!allowed.is_empty() && allowed.iter().all(|name| groups.contains(*name)))
    };
    let found = partitions.iter().filter(theirs);
    found
        .map(|record| record.get("name").text().to_owned())
        .collect()
}

impl Maintenance {
    /// That of a period, from and to a date or an ISO time: the reservations named, those with
    /// the flag that Slurm kept for it, and the partitions of now.
    pub fn of_period(
        slurm: &Slurm,
        (start, end): (&str, &str),
        groups: &BTreeSet<String>,
        reservations: &[String],
    ) -> Result<Self, Error> {
        let kept = slurm.run(&[
            "sacctmgr",
            "-nP",
            "show",
            "reservation",
            "format=name,flags",
            &format!("start={start}"),
            &format!("end={end}"),
        ])?;
        let partitions: Reply = slurm.load_some::<&str>(Kind::Partitions, &[])?;
        Ok(Maintenance {
            reservations: flagged(&kept).chain(reservations.iter().cloned()).collect(),
            partitions: of_administrators(partitions.records(), groups),
        })
    }

    /// Whether a run was maintenance, by the reservation and the partition it ran in.
    pub fn has(&self, reservation: &str, partition: &str) -> bool {
        (!reservation.is_empty() && self.reservations.contains(reservation))
            || self.partitions.contains(partition)
    }
}
