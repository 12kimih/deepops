//! When no job is cancelled for what an alert says of it: Slurm has just started, or a reservation
//! of maintenance is on.

use std::collections::BTreeSet;

use ct_slurm::hosts::hostnames;
use ct_slurm::read::{Kind, num};
use ct_text::Json;
use ct_text::number::float;
use ct_text::text::repr;

use super::super::{Reports, unix};

/// How long after slurmctld started no job is cancelled for an alert.
const STARTED: f64 = 3600.0;

/// Whether a reservation holds back what an alert would cancel: one of every node, or one of
/// maintenance over more than one (the diagnosis of idle nodes holds them one by one).
fn is_window(reservation: &Json, nodes: &BTreeSet<&str>, now: f64) -> bool {
    let at = |key: &str| num(reservation.get(key)).filter(|at| *at != 0).map(float);
    let is_on =
        at("start_time").unwrap_or(0.0) <= now && at("end_time").is_none_or(|end| now < end);
    let held: BTreeSet<String> = hostnames(reservation.get("node_list").text())
        .into_iter()
        .collect();
    let mut flags = reservation.get("flags").items().iter();
    let maintenance = flags.any(|flag| flag.text() == "MAINT") && held.len() > 1;
    is_on && (maintenance || nodes.iter().all(|node| held.contains(*node)))
}

/// When slurmctld started, of what `scontrol show config` prints.
fn started(config: &str) -> Result<Option<f64>, String> {
    let value = config.lines().find_map(|line| {
        let value = line
            .strip_prefix("BOOT_TIME")?
            .trim_start()
            .strip_prefix('=')?;
        value.split_whitespace().next()
    });
    let Some(value) = value else {
        return Ok(None);
    };
    let at: Option<jiff::civil::DateTime> = value.parse().ok();
    let at = at.ok_or_else(|| format!("Invalid isoformat string: {}", repr(value)))?;
    Ok(unix(at))
}

impl Reports<'_> {
    /// Why no job is cancelled now for what an alert says of it; None for no reason. What cannot be
    /// read holds back too.
    pub(super) fn held_back(&self, now: f64) -> Option<String> {
        let unread = |why: String| Some(format!("Slurm was not read: {why}"));
        let config = match self.slurm.run(&["scontrol", "show", "config"]) {
            Ok(config) => config,
            Err(why) => return unread(why.to_string()),
        };
        let started = match started(&config) {
            Ok(started) => started,
            Err(why) => return unread(why),
        };
        let reserved = match self.slurm.load(Kind::Reservations) {
            Ok(reserved) => reserved,
            Err(why) => return unread(why.to_string()),
        };
        let nodes = if reserved.records().is_empty() {
            Vec::new()
        } else {
            match self.slurm.load(Kind::Nodes) {
                Ok(nodes) => nodes.into_records().collect(),
                Err(why) => return unread(why.to_string()),
            }
        };
        match started {
            None => return Some("nobody knows when slurmctld started".to_owned()),
            Some(started) if now - started < STARTED => {
                return Some("slurmctld started less than an hour ago".to_owned());
            }
            Some(_) => {}
        }
        let nodes: BTreeSet<&str> = nodes.iter().map(|node| node.get("name").text()).collect();
        let on = reserved
            .records()
            .iter()
            .find(|one| is_window(one, &nodes, now))?;
        Some(format!("the reservation {} is on", on.get("name").text()))
    }
}
