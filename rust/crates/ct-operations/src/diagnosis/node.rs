//! A GPU node as Slurm has it: whether it is empty, and why it is not one to diagnose.

use std::cell::LazyCell;

use ct_slurm::gres::node_gpus;
use ct_slurm::order::SiteOrder;
use ct_slurm::read::num;
use ct_slurm::states::NodeState;
use ct_text::Json;

use super::config::{Config, DAY};
use super::state::{Outcome, Record};

/// Seconds a node whose diagnosis could not run is left before another try: each one holds the
/// node, and what broke the tool is a person's to mend.
const RETRY: f64 = DAY;
/// The flags of a node with no job on it. PLANNED is one the scheduler keeps free for a job
/// still waiting for others.
const FREE: [&str; 2] = ["IDLE", "PLANNED"];
/// What a reservation that has begun adds.
const RESERVED: [&str; 2] = ["RESERVED", "MAINTENANCE"];
/// A node Slurm is rebooting, or powers down and up by itself: not one to hold.
const AWAY: [&str; 6] = [
    "REBOOT_REQUESTED",
    "REBOOT_ISSUED",
    "POWER_DOWN",
    "POWERED_DOWN",
    "POWERING_DOWN",
    "POWERING_UP",
];

#[derive(Debug, Clone)]
pub(super) struct Node {
    pub(super) name: String,
    /// The request for every GPU of it, "" for a node without any.
    pub(super) gres: String,
    state: NodeState,
    pub(super) reason: String,
    /// The reservation it is in, "" for none.
    reservation: String,
    /// When it last booted, in seconds since 1970.
    booted: i64,
}

impl Node {
    /// The site's order is read once a node with GPUs is met, and not before: a facts file that is
    /// broken is complained of there alone.
    pub(super) fn of(record: &Json, order: &LazyCell<SiteOrder>) -> Self {
        let text = |key: &str| record.get(key).text().to_owned();
        let gpus = node_gpus(record.get("gres").text()).into_iter();
        let mut gpus: Vec<_> = gpus
            .map(|(kind, count)| (order.gpu_type(&kind), kind, count))
            .collect();
        gpus.sort();
        let gres: Vec<String> = gpus
            .into_iter()
            .map(|(_, kind, count)| {
                if kind.is_empty() {
                    format!("gpu:{count}")
                } else {
                    format!("gpu:{kind}:{count}")
                }
            })
            .collect();
        Node {
            name: text("name"),
            gres: gres.join(","),
            state: NodeState::of(record.get("state")),
            reason: text("reason"),
            reservation: text("reservation"),
            booted: num(record.get("boot_time")).unwrap_or(0),
        }
    }

    fn has_any(&self, flags: &[&str]) -> bool {
        self.state
            .flags()
            .iter()
            .any(|flag| flags.contains(&flag.as_str()))
    }

    /// Whether it is in this reservation.
    fn is_in(&self, own: Option<&str>) -> bool {
        own.is_some_and(|own| !own.is_empty() && self.reservation == own)
    }

    /// Whether it has no job and may be taken: free, in no reservation but its own.
    pub(super) fn is_empty(&self, own: Option<&str>) -> bool {
        let ours = self.is_in(own);
        let free = |flag: &String| {
            let flag = flag.as_str();
            FREE.contains(&flag) || (ours && RESERVED.contains(&flag))
        };
        self.has_any(&["IDLE"])
            && self.state.flags().iter().all(free)
            && (ours || self.reservation.is_empty())
    }

    /// Why it is not one to diagnose, None when it is, busy or not: out of service, on its way
    /// out, or in a reservation that is not its own.
    pub(super) fn away(&self, own: Option<&str>) -> Option<String> {
        if !self.is_in(own) && (!self.reservation.is_empty() || self.has_any(&RESERVED)) {
            let inside = if self.reservation.is_empty() {
                "(not named)"
            } else {
                &self.reservation
            };
            return Some(format!("in the reservation {inside}"));
        }
        if !matches!(self.state.class(), "down" | "drain") && !self.has_any(&AWAY) {
            return None;
        }
        Some(if self.reason.is_empty() {
            self.state.full()
        } else {
            self.reason.clone()
        })
    }

    /// Whether it is to be diagnosed now, by the record of its last try.
    pub(super) fn is_due(&self, record: Option<&Record>, config: &Config, now: f64) -> bool {
        let booted = ct_text::number::float(self.booted);
        let Some(record) = record else {
            return true;
        };
        let (diagnosed, tried) = (record.diagnosed().seconds(), record.attempted().seconds());
        if record.result() == Some(Outcome::Error) && now - tried < RETRY && booted <= tried {
            return false;
        }
        diagnosed <= now - config.period_days * DAY || booted > diagnosed || record.drained()
    }
}
