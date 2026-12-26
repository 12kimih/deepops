//! Which nodes are due for a power cycle, and why the others are not.

use std::collections::BTreeMap;
use std::time::{Duration, Instant};

use ct_site::Site;
use ct_slurm::read::num;
use ct_slurm::states::{NodeState, node_reason, node_reason_joined};
use ct_sys::exits::Failure;
use ct_sys::{at_once, signals};
use ct_text::Json;

use super::act::{CAPPED, REASON};
use super::config::{Bmc, Config};
use super::log;
use super::probe::{Answer, Ask, answer, ask, power_on};
use super::state::{Kept, Record, Status};
use crate::stamp::Stamp;

/// For how long every run must have found a node silent with its power on: that the power is on
/// says nothing of the operating system.
const HUNG_SECONDS: f64 = 300.0;
/// How many nodes are asked at a time, and how long after its begin a look still asks another:
/// well within the unit's time.
const WORKERS: usize = 32;
const ASK: Duration = Duration::from_secs(300);
/// Slurm's flags of a node a plan holds: a maintenance reservation, a reboot issued or asked
/// for, and the power saving states.
const PLANNED: [&str; 7] = [
    "MAINTENANCE",
    "REBOOT_ISSUED",
    "REBOOT_REQUESTED",
    "POWER_DOWN",
    "POWERED_DOWN",
    "POWERING_DOWN",
    "POWERING_UP",
];

/// A node as Slurm has it.
#[derive(Debug, Clone)]
pub(super) struct Node {
    pub(super) name: String,
    /// Where Slurm reaches it, "" where it says none.
    address: String,
    /// slurmd's port.
    port: Option<u16>,
    /// When the node and its slurmd started, as slurmd told when it last registered.
    started: [Option<i64>; 2],
    state: NodeState,
    pub(super) reason: String,
    reason_by: String,
}

impl Node {
    pub(super) fn of(record: &Json) -> Self {
        let text = |key: &str| record.get(key).text().to_owned();
        Node {
            name: text("name"),
            address: text("address"),
            port: record
                .get("port")
                .as_int()
                .and_then(|port| u16::try_from(port).ok())
                .filter(|&port| port > 0),
            started: ["boot_time", "slurmd_start_time"].map(|key| num(record.get(key))),
            state: NodeState::of(record.get("state")),
            reason: text("reason"),
            reason_by: text("reason_set_by_user"),
        }
    }

    fn has(&self, flag: &str) -> bool {
        self.state.flags().iter().any(|own| own == flag)
    }

    /// When its slurmd last registered, as far as Slurm keeps it: never when unknown or, by the
    /// node's own clock, still to come.
    fn registered(&self, now: f64) -> Stamp {
        let told = self.started.iter().flatten().copied().map(Stamp::Whole);
        told.filter(|at| at.seconds() <= now)
            .fold(Stamp::NEVER, Stamp::or_later)
    }

    /// What holds it from a cycle: a plan, a reason someone other than Slurm and this tool set,
    /// or this tool's own word that it is left for a person.
    fn held(&self, slurm_user: &str) -> Option<Status> {
        let reason = node_reason(&self.reason);
        if PLANNED.iter().any(|flag| self.has(flag)) {
            return Some(Status::Planned);
        }
        if reason.starts_with(CAPPED) {
            return Some(Status::Capped);
        }
        // slurmctld that adds a message to a reason records itself as the setter of the whole.
        let slurms = self.reason_by == slurm_user && !node_reason_joined(&self.reason);
        (!reason.is_empty() && !reason.starts_with(REASON) && !slurms).then_some(Status::Person)
    }
}

/// What a look found for a node.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Found {
    /// To be power-cycled.
    Due,
    Left(Status),
}

/// Every node that has not responded for too long, with what was found, in the site's order. The
/// records follow: since when, since when silent, and when a BMC did not say the power was on.
/// The checks that ask the node and its BMC run only where every cheaper one passed, [`WORKERS`]
/// at a time and none after [`ASK`].
pub(super) fn look(
    nodes: &[Node],
    kept: &mut Kept,
    config: &Config,
    now: f64,
) -> Result<Vec<(String, Found)>, Failure> {
    let mut found = BTreeMap::new();
    let mut asking = Vec::new();
    for node in nodes {
        let Some(bmc) = config.targets.get(&node.name) else {
            continue;
        };
        let record = kept.entry(node.name.clone()).or_default();
        if !node.has("NOT_RESPONDING") {
            (record.since, record.silent, record.status) = (None, None, None);
            continue;
        }
        let since = record.since.filter(|since| !since.is_never());
        let since = since
            .unwrap_or(Stamp::Part(now))
            .or_later(node.registered(now));
        record.since = Some(since);
        // By the clock of the day: one set forward makes a node silent for a minute look gone for
        // as long. The checks that ask the node itself still hold it back.
        if now - since.seconds() < config.after {
            (record.silent, record.status) = (None, None);
            continue;
        }
        let cooling = !record.last.is_never() && now - record.last.seconds() < config.cooldown;
        let held = node.held(&config.slurm_user);
        if let Some(status) = held.or_else(|| cooling.then_some(Status::Cooldown)) {
            record.silent = None;
            found.insert(node.name.clone(), Found::Left(status));
        } else {
            asking.push((node, bmc));
        }
    }
    let until = Instant::now() + ASK;
    let said = at_once(&asking, WORKERS, |&(node, bmc)| {
        if Instant::now() < until {
            ask_both(node, bmc, config)
        } else {
            Said::Unasked("too many nodes to ask in one run".to_owned())
        }
    });
    // Ctrl-C ends the look: a question it cut short was not answered with a no.
    signals::check()?;
    for ((node, _), said) in asking.into_iter().zip(said) {
        let record = kept.entry(node.name.clone()).or_default();
        let judged = judged(&node.name, record, config, now, said)?;
        found.insert(node.name.clone(), judged);
    }
    if found.is_empty() {
        return Ok(Vec::new());
    }
    let site = Site::load();
    let mut found: Vec<_> = found.into_iter().collect();
    found.sort_by_cached_key(|(name, _)| site.host_key(name));
    hold_back(&mut found, config)?;
    Ok(found)
}

/// Holds every due node where more of them are due at once than one node's fault explains.
fn hold_back(found: &mut [(String, Found)], config: &Config) -> Result<(), Failure> {
    let due: Vec<&str> = found
        .iter()
        .filter(|(_, found)| *found == Found::Due)
        .map(|(name, _)| name.as_str())
        .collect();
    if i64::try_from(due.len()).unwrap_or(i64::MAX) <= config.max_nodes {
        return Ok(());
    }
    log(&format!(
        "{} nodes gone at once ({}), more than {}: none is cycled",
        due.len(),
        due.join(", "),
        config.max_nodes
    ))?;
    for (_, found) in found.iter_mut().filter(|(_, found)| *found == Found::Due) {
        *found = Found::Left(Status::Held);
    }
    Ok(())
}

/// What a node, and then its BMC, said.
enum Said {
    Alive,
    /// Whether it is alive could not be asked, with why.
    Unasked(String),
    /// Silent on every way: the power as its BMC says it, None where it did not, and its words.
    Silent(Option<bool>, String),
}

fn ask_both(node: &Node, bmc: &Bmc, config: &Config) -> Said {
    let address = if node.address.is_empty() {
        &node.name
    } else {
        &node.address
    };
    let ports = [Some(config.ssh_port), node.port, config.exporter_port];
    let ports: Vec<u16> = ports.into_iter().flatten().collect();
    match answer(address, &ports) {
        Answer::Alive => Said::Alive,
        Answer::Unasked(why) => Said::Unasked(why),
        Answer::Silent | Answer::Nowhere => {
            let said = ask(bmc, config, Ask::Status);
            let power = said.as_deref().ok().and_then(power_on);
            let (Ok(text) | Err(text)) = said;
            Said::Silent(power, text)
        }
    }
}

/// What is found of a node that nothing holds, from what it and its BMC said.
fn judged(
    name: &str,
    record: &mut Record,
    config: &Config,
    now: f64,
    said: Said,
) -> Result<Found, Failure> {
    let (power, text) = match said {
        Said::Silent(power, text) => (power, text),
        Said::Alive => {
            record.silent = None;
            return Ok(Found::Left(Status::Answers));
        }
        Said::Unasked(why) => {
            record.silent = None;
            log(&format!(
                "{name}: left alone, it could not be asked whether it is alive: {why}"
            ))?;
            return Ok(Found::Left(Status::Unasked));
        }
    };
    if power != Some(true) {
        record.unpowered = Stamp::Part(now);
        record.silent = None;
    }
    let status = match power {
        None => {
            log(&format!(
                "{name}: its BMC did not say the power state: {text}"
            ))?;
            Status::BmcError
        }
        Some(false) => Status::Off,
        Some(true) => {
            let silent = record.silent.filter(|silent| !silent.is_never());
            let silent = silent.unwrap_or(Stamp::Part(now));
            record.silent = Some(silent);
            let recent = record.recent(now, config.window).len();
            if now - record.unpowered.seconds() < config.cooldown {
                Status::Cooldown
            } else if now - silent.seconds() < HUNG_SECONDS {
                Status::Silent
            } else if i64::try_from(recent).unwrap_or(i64::MAX) >= config.max_cycles {
                Status::Capped
            } else {
                return Ok(Found::Due);
            }
        }
    };
    Ok(Found::Left(status))
}
