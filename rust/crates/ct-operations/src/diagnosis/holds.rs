//! The reservations that hold nodes for their diagnosis: made, moved up and let go.

use std::collections::{BTreeMap, BTreeSet};

use ct_slurm::hosts::hostnames;
use ct_slurm::jobs::job_ends;
use ct_slurm::read::num;
use ct_slurm::{Error, Kind, Reply, Slurm};
use ct_sys::exits::Failure;
use ct_sys::{signals, time};
use indexmap::IndexMap;

use super::config::{Config, PURGE_MINUTES};
use super::log;
use super::node::Node;
use super::run::release;
use super::state::{Record, State};
use crate::stamp::Stamp;

/// A reservation, this program's or another's.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct Booking {
    nodes: BTreeSet<String>,
    pub(super) start: Stamp,
    end: Stamp,
}

/// Slurm's reservations by their names.
pub(super) fn booked(reply: &Reply) -> BTreeMap<String, Booking> {
    let booking = |record: &ct_text::Json| {
        let at = |key: &str| num(record.get(key)).filter(|&at| at != 0);
        let booking = Booking {
            nodes: hostnames(record.get("node_list").text())
                .into_iter()
                .collect(),
            start: at("start_time").map_or(Stamp::NEVER, Stamp::Whole),
            end: at("end_time").map_or(Stamp::ENDLESS, Stamp::Whole),
        };
        (record.get("name").text().to_owned(), booking)
    };
    reply.records().iter().map(booking).collect()
}

/// Whether a look may change anything.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Mode {
    Real,
    /// It says what it would do.
    Dry,
}

/// A change of a node's reservation.
#[derive(Debug, Clone, Copy, PartialEq)]
enum Change {
    Release,
    MoveUp(Stamp),
    Reserve(Stamp),
}

impl Change {
    fn words(self) -> &'static str {
        match self {
            Change::Release => "release",
            Change::MoveUp(_) => "move up",
            Change::Reserve(_) => "reserve",
        }
    }
}

/// One look, with what it read and what it changed so far.
pub(super) struct Look<'a> {
    pub(super) config: &'a Config,
    pub(super) slurm: &'a Slurm,
    /// The nodes looked at, in the site's order.
    pub(super) nodes: IndexMap<&'a str, &'a Node>,
    pub(super) state: &'a State,
    pub(super) booked: BTreeMap<String, Booking>,
    /// When each node's last job ends: read once, and only where a node waits for it.
    pub(super) ends: Option<IndexMap<String, Option<i64>>>,
    /// Whether one node was asked for: it is due whenever it was diagnosed.
    pub(super) asked: bool,
    pub(super) mode: Mode,
    pub(super) now: Stamp,
}

impl Look<'_> {
    /// A time as a person reads it: the clock today, else the date with it.
    pub(super) fn moment(&self, at: Stamp) -> String {
        let local = |at: Stamp| time::local(at.whole());
        time::moment(local(at), local(self.now), time::OtherDay::Date)
    }

    /// A time as scontrol takes one, in this host's zone; "now" once it is past.
    fn clock(&self, at: Stamp) -> String {
        if at.seconds() <= self.now.seconds() {
            "now".to_owned()
        } else {
            time::iso_second(time::local(at.whole()))
        }
    }

    /// When a node's last job ends, None for a node without one on record.
    fn end_of(&mut self, node: &str) -> Result<Option<Stamp>, Failure> {
        let ends = match self.ends.take() {
            Some(ends) => ends,
            None => job_ends(self.slurm.load(Kind::Jobs)?.records()),
        };
        let end = ends
            .get(node)
            .map(|end| end.map_or(Stamp::ENDLESS, Stamp::Whole));
        self.ends = Some(ends);
        Ok(end)
    }

    /// The reservation, other than its own, that has a node within its hold from a start.
    fn clash(&self, node: &str, start: Stamp) -> Option<&str> {
        let own = self.config.reservation_of(node);
        let end = start.plus(self.config.hold_minutes().saturating_mul(60));
        let overlaps = |other: &Booking| {
            other.nodes.contains(node)
                && other.start.seconds() < end.seconds()
                && start.seconds() < other.end.seconds()
        };
        self.booked
            .iter()
            .find(|(name, other)| **name != own && overlaps(other))
            .map(|(name, _)| name.as_str())
    }

    /// Makes a change in Slurm (says it alone on a dry run); whether it took. What Slurm refuses,
    /// a job having landed since the look above all, is another look's to try.
    fn act(&self, node: &str, change: Change) -> Result<bool, Failure> {
        if self.mode == Mode::Dry {
            log(&format!("{node}: dry run: would {}", change.words()))?;
            return Ok(true);
        }
        let changed = self.change(node, change);
        // Ctrl-C ends the look: Slurm refused nothing.
        signals::check()?;
        if let Err(error) = changed {
            log(&format!(
                "{node}: Slurm refused to {} it: {error}",
                change.words()
            ))?;
            return Ok(false);
        }
        Ok(true)
    }

    fn change(&self, node: &str, change: Change) -> Result<(), Error> {
        let own = self.config.reservation_of(node);
        let name = format!("ReservationName={own}");
        match change {
            Change::Release => release(&own, self.slurm),
            // Slurm refuses it, the hold as it was, where a job on the node may run past it.
            Change::MoveUp(start) => {
                let start = format!("StartTime={}", self.clock(start));
                self.slurm.run(&["scontrol", "update", &name, &start])?;
            }
            Change::Reserve(start) => {
                let nodes = format!("Nodes={node}");
                let start = format!("StartTime={}", self.clock(start));
                let duration = format!("Duration={}", self.config.hold_minutes());
                let flags = format!("Flags=MAINT,PURGE_COMP={PURGE_MINUTES}");
                self.slurm.run(&[
                    "scontrol",
                    "create",
                    "reservation",
                    &name,
                    &nodes,
                    &start,
                    &duration,
                    "Users=root",
                    &flags,
                ])?;
            }
        }
        Ok(())
    }

    /// Brings the holds made at earlier looks up to now: those of nodes no longer to be
    /// diagnosed go, and the others begin when the node's jobs now end. The nodes that are empty
    /// within their hold.
    pub(super) fn keep_holds(&mut self) -> Result<Vec<String>, Failure> {
        let mut ready = Vec::new();
        let nodes: Vec<(&str, &Node)> = self
            .nodes
            .iter()
            .map(|(&name, &node)| (name, node))
            .collect();
        for (name, node) in nodes {
            let own = self.config.reservation_of(name);
            let Some(mut start) = self.booked.get(&own).map(|hold| hold.start) else {
                continue;
            };
            let other = self
                .clash(name, start)
                .map(|other| format!("the reservation {other} has it"));
            if let Some(why) = node.away(Some(&own)).or(other) {
                log(&format!("{name}: no longer waited for: {why}"))?;
                if self.act(name, Change::Release)? {
                    self.booked.remove(&own);
                }
                continue;
            }
            // Without a job of its own on record a node still busy (one just started or just
            // ending) keeps its hold as it is.
            let empty = node.is_empty(Some(&own));
            let wanted = if empty {
                self.now
            } else {
                self.end_of(name)?.unwrap_or(start).or_later(self.now)
            };
            let sooner = start.seconds() > self.now.seconds() && wanted.seconds() < start.seconds();
            if sooner && self.act(name, Change::MoveUp(wanted))? {
                start = wanted;
                if let Some(hold) = self.booked.get_mut(&own) {
                    hold.start = start;
                }
            }
            if empty && start.seconds() <= self.now.seconds() {
                ready.push(name.to_owned());
            }
        }
        Ok(ready)
    }

    fn is_due(&self, node: &Node) -> bool {
        let record = self.state.nodes.get(&node.name);
        self.asked || node.is_due(record, self.config, self.now.seconds())
    }

    fn is_held(&self, node: &str) -> bool {
        self.booked.contains_key(&self.config.reservation_of(node))
    }

    /// Reserves busy nodes that are due, up to `reserved_nodes` in all, by when their jobs end and
    /// how long they have waited.
    pub(super) fn reserve_next(&mut self) -> Result<(), Failure> {
        let held = self.nodes.keys().filter(|name| self.is_held(name)).count();
        let held = i64::try_from(held).unwrap_or(i64::MAX);
        let most = self.config.reserved_nodes.max(i64::from(self.asked));
        let mut room = most.saturating_sub(held);
        let waiting: Vec<&str> = self
            .nodes
            .iter()
            .filter(|(name, node)| {
                !self.is_held(name)
                    && !node.is_empty(None)
                    && node.away(None).is_none()
                    && self.is_due(node)
            })
            .map(|(&name, _)| name)
            .collect();
        if room <= 0 || waiting.is_empty() {
            return Ok(());
        }
        let mut turns = Vec::with_capacity(waiting.len());
        for name in waiting {
            let until = self.end_of(name)?.unwrap_or(self.now).or_later(self.now);
            let since = self.state.waiting_since(name, self.now);
            turns.push((until.seconds() + since.seconds(), name, until));
        }
        // Those alike stay in the site's order.
        turns.sort_by(|(a, ..), (b, ..)| a.total_cmp(b));
        for (_, name, start) in turns {
            if room <= 0 {
                break;
            }
            if start == Stamp::ENDLESS {
                if self.asked {
                    log(&format!(
                        "{name}: a job on it has no time limit, so no end to reserve it from"
                    ))?;
                }
                continue;
            }
            if let Some(other) = self.clash(name, start) {
                if self.asked {
                    log(&format!(
                        "{name}: the reservation {other} has it when its jobs end"
                    ))?;
                }
                continue;
            }
            if self.act(name, Change::Reserve(start))? {
                room -= 1;
                self.book(name, start);
                log(&format!(
                    "{name}: reserved for its diagnosis from {}, when its jobs end at the latest; jobs that end before then still start on it",
                    self.moment(start)
                ))?;
            }
        }
        Ok(())
    }

    fn book(&mut self, node: &str, start: Stamp) {
        let booking = Booking {
            nodes: BTreeSet::from([node.to_owned()]),
            start,
            end: start.plus(self.config.hold_minutes().saturating_mul(60)),
        };
        self.booked
            .insert(self.config.reservation_of(node), booking);
    }

    /// The idle node that is due, the one diagnosed longest ago first, now held; None for none.
    pub(super) fn take_idle(&self) -> Result<Option<String>, Failure> {
        let last = |name: &str| {
            let record = self.state.nodes.get(name);
            record.map_or(Stamp::NEVER, Record::diagnosed).seconds()
        };
        let mut nodes: Vec<(&str, &Node)> = self
            .nodes
            .iter()
            .map(|(&name, &node)| (name, node))
            .collect();
        // Those alike stay in the site's order.
        nodes.sort_by(|(a, _), (b, _)| last(a).total_cmp(&last(b)));
        for (name, node) in nodes {
            let free =
                node.is_empty(None) && !self.is_held(name) && self.clash(name, self.now).is_none();
            if free && self.is_due(node) && self.act(name, Change::Reserve(self.now))? {
                return Ok(Some(name.to_owned()));
            }
        }
        Ok(None)
    }
}
