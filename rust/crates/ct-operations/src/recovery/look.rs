//! Which nodes are due for a power cycle, and why the others are not.

use ct_site::Site;
use ct_slurm::states::{NodeState, node_reason, node_reason_joined};
use ct_sys::exits::Failure;
use ct_sys::signals;
use ct_text::Json;
use indexmap::IndexMap;

use super::act::{CAPPED, REASON};
use super::config::{Bmc, Config};
use super::log;
use super::probe::{Answer, Ask, answer, ask, power_on};
use super::state::{Kept, Record, Status};
use crate::stamp::Stamp;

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
            state: NodeState::of(record.get("state")),
            reason: text("reason"),
            reason_by: text("reason_set_by_user"),
        }
    }

    fn has(&self, flag: &str) -> bool {
        self.state.flags().iter().any(|own| own == flag)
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

/// Every node that has not responded for too long, with what was found. The records follow:
/// since when, and when a BMC did not say the power was on. In the site's order of hosts.
pub(super) fn look(
    nodes: &[Node],
    kept: &mut Kept,
    config: &Config,
    now: f64,
    site: &Site,
) -> Result<IndexMap<String, Found>, Failure> {
    let mut found = IndexMap::new();
    for node in nodes {
        let Some(bmc) = config.targets.get(&node.name) else {
            continue;
        };
        let record = kept.entry(node.name.clone()).or_default();
        if !node.has("NOT_RESPONDING") {
            record.since = None;
            record.status = None;
            continue;
        }
        let since = *record
            .since
            .take_if(|since| !since.is_never())
            .get_or_insert(Stamp::Part(now));
        record.since = Some(since);
        // By the clock of the day: one set forward makes a node silent for a minute look gone for
        // as long. The checks that ask the node itself still hold it back.
        if now - since.seconds() < config.after {
            record.status = None;
            continue;
        }
        found.insert(node.name.clone(), of(node, bmc, record, config, now)?);
    }
    found.sort_by_cached_key(|name, _| site.host_key(name));
    let due: Vec<&str> = found
        .iter()
        .filter(|(_, found)| **found == Found::Due)
        .map(|(name, _)| name.as_str())
        .collect();
    if i64::try_from(due.len()).unwrap_or(i64::MAX) > config.max_nodes {
        log(&format!(
            "{} nodes gone at once ({}), more than {}: none is cycled",
            due.len(),
            due.join(", "),
            config.max_nodes
        ))?;
        for found in found.values_mut().filter(|found| **found == Found::Due) {
            *found = Found::Left(Status::Held);
        }
    }
    Ok(found)
}

/// One node's checks. The node and its BMC are asked only where every cheaper one passed.
fn of(
    node: &Node,
    bmc: &Bmc,
    record: &mut Record,
    config: &Config,
    now: f64,
) -> Result<Found, Failure> {
    let cooling = |last: Stamp| now - last.seconds() < config.cooldown;
    if let Some(status) = node.held(&config.slurm_user) {
        return Ok(Found::Left(status));
    }
    if !record.last.is_never() && cooling(record.last) {
        return Ok(Found::Left(Status::Cooldown));
    }
    let address = if node.address.is_empty() {
        &node.name
    } else {
        &node.address
    };
    let answer = answer(address, config.ssh_port);
    // Ctrl-C ends the look: a question it cut short was not answered with a no.
    signals::check()?;
    match answer {
        Answer::Silent => {}
        Answer::Alive => return Ok(Found::Left(Status::Answers)),
        Answer::Unasked(why) => {
            log(&format!(
                "{}: left alone, it could not be asked whether it is alive: {why}",
                node.name
            ))?;
            return Ok(Found::Left(Status::Unasked));
        }
    }
    let said = ask(bmc, config, Ask::Status);
    signals::check()?;
    let power = said.as_deref().ok().and_then(power_on);
    if power != Some(true) {
        record.unpowered = Stamp::Part(now);
    }
    Ok(match power {
        None => {
            let (Ok(text) | Err(text)) = said;
            log(&format!(
                "{}: its BMC did not say the power state: {text}",
                node.name
            ))?;
            Found::Left(Status::BmcError)
        }
        Some(false) => Found::Left(Status::Off),
        Some(true) if cooling(record.unpowered) => Found::Left(Status::Cooldown),
        Some(true) => {
            let recent = record.recent(now, config.window).len();
            if i64::try_from(recent).unwrap_or(i64::MAX) >= config.max_cycles {
                Found::Left(Status::Capped)
            } else {
                Found::Due
            }
        }
    })
}
