//! The compute nodes' monthly update, one node at a time, through Slurm.
//!
//! The stacks held back between the rounds (the kernel, the driver, Slurm) change only with a
//! reboot, and only on a node with no job. Each step asks Slurm to reboot the next node when it is
//! empty: Slurm drains it, waits for its jobs to end, runs the node's `RebootProgram`, which
//! upgrades every package first, and puts the node back when slurmd registers again. Nothing here
//! holds a node or waits: each step reads Slurm and acts once.
//!
//! One node is in the round at a time. When none is, every node still pending is read. One out of
//! service is passed over for now, as is one with nothing to do; what cannot be read is never
//! "nothing to do". Of the rest, the node whose jobs end soonest is taken. A node passed over is
//! looked at again at the next pick, and when none is left to take the round ends.
//!
//! A node that comes back drained or down for another reason, whose reboot Slurm gave up on, or
//! that is in service again without having booted, stops the round: it stays as it is for an
//! administrator. Where the GPU diagnoses are deployed each GPU node is diagnosed once it is back,
//! before anyone's job, and one that fails twice stops the round too: what the update installed
//! may have caused it.
//!
//! The round is armed only on the reboot program it was made for: with any other each node would
//! reboot without upgrading, and be counted as done.

mod cluster;
mod config;
mod facts;
mod round;
mod step;

use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_slurm::Slurm;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::files::{self, write_textfile};
use ct_sys::kept::Reader;
use ct_sys::{output, time};

use crate::diagnosis::update::Diagnoses;
use cluster::unarmed;
use config::Config;
use round::Round;
use step::{Done, Step};

const NAME: &str = "rolling-updates";
/// How long a start or a step waits for the other: the start's unit gives it five minutes, and a
/// step may be diagnosing a node for longer.
const STATE_WAIT: Duration = Duration::from_secs(240);
/// The status of a round that may not ask for a node.
const REFUSED: u8 = 1;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Command {
    /// Begins this month's round.
    Start,
    /// Moves the round on.
    Step,
    /// Says where the round stands, and changes nothing.
    Status,
    /// Refuses unless slurmctld runs the update's reboot program.
    Check,
}

impl Command {
    fn read(word: &str) -> Option<Self> {
        Some(match word {
            "start" => Command::Start,
            "step" => Command::Step,
            "status" => Command::Status,
            "check" => Command::Check,
            _ => return None,
        })
    }
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let asked = match arguments.as_slice() {
        [path, word] => Command::read(word).map(|command| (path, word, command)),
        _ => None,
    };
    let Some((path, word, command)) = asked else {
        output::say("usage: rolling-updates CONFIG.json start|step|status|check");
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        let config = Config::load(path)?;
        if command == Command::Status {
            output::write(&Round::load(&config.state, Reader::Passing)?.text())?;
            return Ok(OK);
        }
        // The timers of the start and of the steps both read, change and write the state: a step
        // that saved what it read before a start would lose the month's round, and a start what it
        // read before a step the node just asked for, so two would drain at once.
        let _turn = files::alone(&config.state, word, STATE_WAIT)?;
        act(&config, command)
    })
}

fn log(line: &str) -> Result<(), Failure> {
    output::write(&format!("{NAME}: {line}\n"))
}

/// A start, a step or a check, with the state held.
fn act(config: &Config, command: Command) -> Result<u8, Failure> {
    let now = time::now();
    let reader = if command == Command::Check {
        Reader::Passing
    } else {
        Reader::Holding
    };
    let mut round = Round::load(&config.state, reader)?;
    let slurm = Slurm::from_env();
    let done = if command == Command::Step {
        let diagnoses = Diagnoses::load(&config.diagnoses)?;
        let step = Step {
            config,
            slurm: &slurm,
            diagnoses: diagnoses.as_ref(),
            now,
        };
        step.go(&mut round)?
    } else {
        let refused = unarmed(&slurm, config)?;
        for why in &refused {
            output::say(&format!("{NAME}: not armed: {why}"));
        }
        if !refused.is_empty() {
            return Ok(REFUSED);
        }
        if command == Command::Check {
            return Ok(OK);
        }
        let mut done = Done::default();
        if round.start(&config.nodes, now) {
            let (name, count) = (round.name(), config.nodes.len());
            done.said
                .push(format!("round {name} begins over {count} nodes"));
        }
        done
    };
    round.save(&config.state)?;
    for line in &done.said {
        log(line)?;
    }
    let metrics = round.metrics(now, &config.nodes);
    write_textfile(&config.textfile, &metrics, config.kept.as_deref())?;
    Ok(if done.refused.is_empty() { OK } else { REFUSED })
}
