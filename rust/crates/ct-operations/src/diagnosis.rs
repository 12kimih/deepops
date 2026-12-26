//! NVIDIA's DCGM diagnostics on every GPU node, between its jobs.
//!
//! A node is diagnosed only while no job is on it, and no job is ever stopped for it. A look (a
//! timer's, every few minutes) reads Slurm and does at most one diagnosis:
//!
//! 1. a node is due `period_days` after its last diagnosis; an idle one is taken as it is;
//! 2. a cluster kept busy has no idle node for months, so one that jobs are using is reserved
//!    from the moment Slurm has its last job end by. Jobs that end before then still start on it.
//!    The start is moved up at every look as jobs end early, and the node diagnosed as soon as it
//!    is empty. No more than `reserved_nodes` are reserved at once, first the one whose jobs end
//!    soonest, a day it has gone without a diagnosis counting as a day sooner: by the end of its
//!    jobs alone the same few nodes came round again and others were never reached;
//! 3. a node is due at once when it has booted since its last diagnosis, or was drained by a
//!    failure and is back.
//!
//! A node that is drained, down, rebooting, powered down or in someone else's reservation is left
//! alone, and one reserved that becomes so is freed. A job without an end cannot be waited for.
//!
//! The reservation is MAINT without `IGNORE_JOBS`, so Slurm itself refuses to make it, or to move
//! it, over a job that would still run: a job that landed since the look costs a try, never the
//! job. MAINT also lets it overlap other reservations, so those are read and kept clear of here.
//! It is kept by slurmctld through a restart, and needs no memory here: the next look finds it by
//! its name. Should this program die, `PURGE_COMP` frees the node.

mod config;
mod holds;
mod metrics;
mod node;
mod run;
mod state;
pub(crate) mod update;
mod verdict;

use std::cell::LazyCell;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::plain::{Arg, Given, Parser};
use ct_cli::run_main;
use ct_slurm::order::SiteOrder;
use ct_slurm::{Kind, Slurm};
use ct_sys::exits::{Failure, OK};
use ct_sys::files::{self, Hold};
use ct_sys::kept::Reader;
use ct_sys::{output, time};
use indexmap::IndexMap;

use crate::stamp::Stamp;
use config::Config;
use holds::{Look, Mode};
use node::Node;
use state::State;

const NAME: &str = "gpu-diag-idle";
const DESCRIPTION: &str = "DCGM diagnostics on the GPU nodes, between their jobs.";

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let parser = Parser::new(
        NAME,
        DESCRIPTION,
        vec![
            Arg::word("action").choices(&["run", "publish"]),
            Arg::word("config"),
            Arg::option(&["--node"])
                .default("")
                .help("look at this node alone, and take it as due now"),
            Arg::flag(&["--dry-run"]).help("say what the look would do; change nothing"),
        ],
    );
    let given = match parser.parse(&arguments) {
        Ok(given) => given,
        Err(failure) => return ExitCode::from(failure.status().0),
    };
    run_main(NAME, || act(&given))
}

/// A line for the journal, or for the person who runs it.
fn log(line: &str) -> Result<(), Failure> {
    output::write(&format!("{NAME}: {line}\n"))
}

fn act(given: &Given) -> Result<u8, Failure> {
    let config = Config::load(given.text("config").unwrap_or_default())?;
    if given.text("action") == Some("publish") {
        metrics::publish(&State::read(&config, Reader::Passing)?, &config)?;
        return Ok(OK);
    }
    let asked = given.text("node").filter(|node| !node.is_empty());
    // One look at a time (the timer's, a person's): two would diagnose one node at once.
    let mut turn = config.state_file.clone().into_os_string();
    turn.push(".look");
    let _turn = match files::hold(&PathBuf::from(turn), NAME, Duration::ZERO)? {
        Hold::Ours(turn) => turn,
        Hold::Theirs(holder) => {
            let busy = format!("another look is under way: {holder}");
            if asked.is_some() {
                return Err(Failure::CannotRun(busy));
            }
            log(&busy)?;
            return Ok(OK);
        }
    };
    let mode = if given.on("dry_run") {
        Mode::Dry
    } else {
        Mode::Real
    };
    look(&config, asked, mode)?;
    Ok(OK)
}

/// One look at the GPU nodes (`asked`: at that one, due whenever it was diagnosed): the holds
/// brought up to now, busy nodes reserved, then at most one node diagnosed, so jobs waiting for a
/// node get one between two looks.
fn look(config: &Config, asked: Option<&str>, mode: Mode) -> Result<(), Failure> {
    let now = Stamp::Part(time::now());
    let slurm = Slurm::from_env();
    let order: LazyCell<SiteOrder> = LazyCell::new(SiteOrder::load);
    let found: IndexMap<String, Node> = slurm
        .load(Kind::Nodes)?
        .into_records()
        .map(|record| Node::of(&record, &order))
        .filter(|node| !node.gres.is_empty())
        .map(|node| (node.name.clone(), node))
        .collect();
    let nodes: IndexMap<&str, &Node> = match asked {
        None => {
            let nodes = found.iter().map(|(name, node)| (name.as_str(), node));
            let mut nodes: IndexMap<&str, &Node> = nodes.collect();
            nodes.sort_by_cached_key(|name, _| order.host(name));
            nodes
        }
        Some(name) => {
            let Some(node) = found.get(name) else {
                return Err(Failure::CannotRun(format!(
                    "{name} is not a GPU node Slurm knows"
                )));
            };
            if let Some(why) = node.away(Some(&config.reservation_of(name))) {
                log(&format!("{name}: left alone: {why}"))?;
            }
            IndexMap::from([(name, node)])
        }
    };
    let state = State::read(config, Reader::Passing)?;
    let booked = holds::booked(&slurm.load(Kind::Reservations)?);
    let mut look = Look {
        config,
        slurm: &slurm,
        nodes,
        state: &state,
        booked,
        ends: None,
        asked: asked.is_some(),
        mode,
        now,
    };
    let ready = look.keep_holds()?;
    look.reserve_next()?;
    let own = asked.map(|name| (name, config.reservation_of(name)));
    if let Some((name, own)) = own.filter(|(name, _)| !ready.iter().any(|ready| ready == name))
        && let Some(hold) = look.booked.get(&own)
    {
        let begins = look.moment(hold.start);
        log(&format!(
            "{name}: waits for its jobs, reserved from {begins}"
        ))?;
    }
    let taken = match ready.into_iter().next() {
        Some(name) => Some(name),
        None => look.take_idle()?,
    };
    let booked = look.booked;
    if mode == Mode::Dry {
        return match taken {
            Some(name) => log(&format!("{name}: dry run: would diagnose it")),
            None => log("no node to diagnose now"),
        };
    }
    let reserved = found
        .keys()
        .filter(|name| taken.as_ref() != Some(*name))
        .filter_map(|name| {
            let hold = booked.get(&config.reservation_of(name))?;
            Some((name.clone(), hold.start))
        })
        .collect();
    if let Some((name, node)) = taken.and_then(|name| found.get_key_value(&name)) {
        let record = run::diagnose(node, &config.reservation_of(name), config, &slurm)?;
        // Kept at once: a look that ends early loses no record, a drain done in Slurm least.
        state::note(config, name, &record)?;
        let line = format!(
            "{NAME}: {name}: {} {} {}",
            record.result.word(),
            record.failed.join(","),
            record.why
        );
        output::write(&format!("{}\n", ct_text::text::rstrip(&line)))?;
    }
    state::looked(config, &found, reserved, now)
}
