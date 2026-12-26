//! Power-cycles a Slurm node whose operating system is gone, through its BMC.
//!
//! A node is power-cycled only when all of these hold, checked in this order, each the cheaper
//! first:
//!
//! 1. Slurm has had it `NOT_RESPONDING` for `after_seconds`, counted from the first run that saw
//!    it so (the state file), never from a guess of Slurm's, and anew from its slurmd's last
//!    registration;
//! 2. it is not one a plan or a person holds: no maintenance reservation, no reboot Slurm issued
//!    or was asked for, no power saving state, and no reason but Slurm's own or this tool's: a
//!    person or a health check that drained or downed a node may be at its console;
//! 3. its last cycle, and the last time its BMC did not say the power was on, are
//!    `cooldown_seconds` ago or more: a node booting is left to boot, and after a power cut that
//!    boot first checks its file systems;
//! 4. it is silent on every way it is asked: a ping, and a TCP connection to its SSH port, its
//!    slurmd's and its `node_exporter`'s. Whatever comes back from the node itself is a sign of
//!    life, a refusal and its firewall's no among them; one that could not be asked on some way
//!    is not silent either;
//! 5. its BMC says the chassis power is on: one powered off was switched off on purpose, or has
//!    lost its power. That the power is on says nothing of the operating system, so every run for
//!    five minutes must have found the node silent and its power on;
//! 6. it was cycled fewer than `max_cycles` times within `window_seconds`: one cycled that often
//!    is left DOWN for a person, until that person resumes it or sets another reason;
//! 7. no more than `max_nodes` nodes are due at once: more is a network, a switch, a power feed
//!    or this controller itself, and none is cycled.
//!
//! On enforce the cycle is first written to the state file, whatever comes of it: one that cannot
//! be written is not done, and one the BMC did not confirm in time still starts the cooldown and
//! counts for the cap, for the node may be booting. The node is then set DOWN with a reason, so
//! Slurm gives it no job and requeues or ends what it held, then its BMC power-cycles it. On
//! report every check runs and nothing is set or cycled.

mod act;
mod config;
mod look;
mod metrics;
mod probe;
mod state;

use std::collections::HashSet;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_slurm::{Kind, Slurm};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::files::{self, write_atomic};
use ct_sys::kept::Reader;
use ct_sys::{output, time};

use crate::ended::unplanned;
use config::Config;
use look::Node;

const NAME: &str = "node-recovery";
/// How long a run waits for another, a person's beside the timer's: with all that a run may take
/// after it (`ASK`, the last asks, the cycles) still within what its unit has.
const STATE_WAIT: Duration = Duration::from_mins(1);
const DRY_RUN: &str = "--dry-run";

/// What the first word asks for.
type Action = fn(&Config, Run) -> Result<(), Failure>;

/// Whether a run may change anything.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Run {
    Real,
    /// It says what it would do, and leaves the state and the metrics as they are.
    Dry,
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let words: Vec<&str> = arguments
        .iter()
        .map(String::as_str)
        .filter(|&word| word != DRY_RUN)
        .collect();
    let (action, path): (Action, &str) = match words.as_slice() {
        ["run", path] => (run, path),
        ["publish", path] => (publish, path),
        _ => {
            output::say("usage: node-recovery run|publish CONFIG [--dry-run]");
            return ExitCode::from(CANNOT_RUN);
        }
    };
    let mode = if arguments.iter().any(|word| word == DRY_RUN) {
        Run::Dry
    } else {
        Run::Real
    };
    run_main(NAME, || action(&Config::load(path)?, mode).map(|()| OK))
}

/// A line for the journal: what was found, or what was done.
fn log(line: &str) -> Result<(), Failure> {
    output::write(&format!("{NAME}: {line}\n"))
}

/// What nobody planned for: the run ends before it does anything more.
fn stop(why: &str) -> Failure {
    unplanned(NAME, why)
}

/// The metrics from the kept state, as they are.
fn publish(config: &Config, _: Run) -> Result<(), Failure> {
    let kept = state::read(&config.state_file, Reader::Passing)?;
    write_atomic(
        &config.textfile,
        &metrics::text(&kept, config, time::now()),
        0o644,
    )
}

/// One look at every node with a BMC. Runs take turns: two at once would both find a node due,
/// and both cycle it.
fn run(config: &Config, mode: Run) -> Result<(), Failure> {
    let _turn = match mode {
        Run::Real => Some(files::alone(&config.state_file, NAME, STATE_WAIT)?),
        Run::Dry => None,
    };
    let now = time::now();
    let mut kept = state::read(&config.state_file, Reader::holding(mode == Run::Real))?;
    let nodes: Vec<Node> = Slurm::from_env()
        .load(Kind::Nodes)?
        .into_records()
        .map(|record| Node::of(&record))
        .collect();
    // A node gone from Slurm (renamed, removed) or from the targets is forgotten.
    let there: HashSet<&str> = nodes.iter().map(|node| node.name.as_str()).collect();
    kept.retain(|name, _| config.targets.contains_key(name) && there.contains(name.as_str()));
    let found = look::look(&nodes, &mut kept, config, now)?;
    act::act(found, &nodes, &mut kept, config, now, mode)?;
    if mode == Run::Real {
        state::keep(&mut kept, config, now)?;
    }
    Ok(())
}
