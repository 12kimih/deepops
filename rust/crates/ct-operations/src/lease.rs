//! Which failover host runs the cluster's one-host services now (the primary): a lease in the
//! database every failover host keeps a copy of, so the hosts agree through the database's own
//! quorum and no other service.
//!
//! Each host records that it is alive (hosts: its place in the failover order, when last seen)
//! and holds the lease while no host before it in the order is alive: the first live host holds
//! it, one that returns takes it back from those after it, and a host the database's quorum
//! leaves out cannot write, so it cannot renew. Every time is the database's (NOW(3)), so the
//! hosts' clocks do not matter.
//!
//! Holding the lease starts the systemd target the one-host services are part of; losing it, or
//! not renewing it in time, stops the target before the lease runs out: a host that renewed last
//! at T stops at T + what was left of the lease - [`MARGIN`] intervals (its own monotonic clock),
//! and the next host takes it only after it ran out in the database. Nothing may hold the daemon
//! up past that moment: a statement gets no more time than is left until then, and the start of
//! the target is not waited for. Stopping the daemon stops them and gives the lease up.

mod config;
mod holding;
mod sql;

use std::process::ExitCode;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use ct_cli::plain::{Arg, Given, Parser};
use ct_state::TIMEOUT;
use ct_sys::exits::{Failure, OK, UNKNOWN};
use ct_sys::proc::Call;
use ct_sys::{files, output, signals, time};
use ct_text::number;
use nix::poll::poll;
use signal_hook::consts::{SIGINT, SIGTERM};

use crate::ended::{unplanned, words};
use config::Config;
use holding::Lease;

const NAME: &str = "failover-lease";
const DESCRIPTION: &str = "Which failover host runs the cluster's one-host services now (the primary): a lease in the database every failover host keeps a copy of (roles/galera), so the hosts agree through the database's own quorum and no other service.";
/// Intervals a holder stops its services before its lease runs out: stopping them takes time.
const MARGIN: i64 = 2;
/// How often the metrics are written while nothing changes, in seconds.
const PUBLISH_EVERY: f64 = 60.0;
/// How long systemctl may take over the target.
const SYSTEMCTL: Duration = Duration::from_secs(600);

/// What ends the program before its time.
#[derive(Debug, thiserror::Error)]
enum Error {
    /// A config it cannot run with; the text says it all.
    #[error("{0}")]
    Config(String),
    /// A failure nobody planned for.
    #[error("{0}")]
    Unplanned(String),
}

impl From<Failure> for Error {
    fn from(failure: Failure) -> Self {
        Error::Unplanned(words(&failure))
    }
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let parser = Parser::new(
        NAME,
        DESCRIPTION,
        vec![
            Arg::word("action").choices(&["run", "status"]),
            Arg::word("config"),
        ],
    );
    let given = match parser.parse(&arguments) {
        Ok(given) => given,
        Err(failure) => return ExitCode::from(failure.status().0),
    };
    match act(&given) {
        Ok(status) => ExitCode::from(status),
        Err(Error::Config(why)) => {
            output::say(&why);
            ExitCode::FAILURE
        }
        Err(Error::Unplanned(why)) => ExitCode::from(unplanned(NAME, &why).status().0),
    }
}

fn act(given: &Given) -> Result<u8, Error> {
    let config = Config::load(given.text("config").unwrap_or_default())?;
    if given.text("action") == Some("run") {
        // A daemon that was killed left the services running, on a lease that runs out; and a
        // database that does not answer ends this one at its first statement.
        target(&config, Verb::Stop)?;
        for statement in sql::SCHEMA {
            config.sql(statement, TIMEOUT).map_err(Error::Unplanned)?;
        }
        run(config)?;
        return Ok(OK);
    }
    status(&config)
}

/// Says who holds the lease, and for how long yet.
fn status(config: &Config) -> Result<u8, Error> {
    let rows = match config.sql(sql::HELD, TIMEOUT) {
        Ok(rows) => rows,
        Err(why) => {
            output::say(&why);
            return Ok(UNKNOWN);
        }
    };
    let held = sql::read(&rows).map_err(|error| Error::Unplanned(error.to_string()))?;
    let line = if held.holder.is_empty() || held.left == 0 {
        "nobody\n".to_owned()
    } else {
        let seconds = ct_text::number::float(held.left) / 1000.0;
        format!("{}, {seconds:.0} s left\n", held.holder)
    };
    output::write(&line)?;
    Ok(OK)
}

/// The signals that ask the daemon to stop, looked at between two steps and never inside one: a
/// stop that ended the systemctl it waits for would leave the services running.
struct Stop {
    asked: Arc<AtomicBool>,
    /// Ctrl-C, which also cuts a wait short and ends the program as it does by default.
    interrupted: Arc<AtomicBool>,
}

impl Stop {
    fn catch() -> Result<Self, Error> {
        let stop = Stop {
            asked: Arc::default(),
            interrupted: Arc::default(),
        };
        let caught = [(SIGTERM, &stop.asked), (SIGINT, &stop.interrupted)]
            .into_iter()
            .try_for_each(|(signal, flag)| {
                signal_hook::flag::register(signal, Arc::clone(flag)).map(|_| ())
            });
        caught.map_err(|error| Error::from(Failure::File { path: None, error }))?;
        Ok(stop)
    }

    fn asked(&self) -> bool {
        self.asked.load(Ordering::Relaxed) || self.interrupted()
    }

    fn interrupted(&self) -> bool {
        self.interrupted.load(Ordering::Relaxed)
    }

    /// Waits all of a time, a stop asked for or not.
    fn sleep(&self, time: Duration) {
        let until = Instant::now() + time;
        while !self.interrupted() {
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break;
            }
            // Nothing to watch: only the time and a signal end it, and both are looked at here.
            _ = poll(&mut [], signals::milliseconds(left));
        }
    }
}

/// The daemon: a round each interval; the target follows the lease until a signal ends it.
fn run(config: Config) -> Result<(), Error> {
    let stop = Stop::catch()?;
    let mut daemon = Daemon {
        lease: Lease::new(config),
        running: None,
        seen: 0.0,
    };
    let ended = daemon.rounds(&stop);
    // Whatever ended the rounds, the services do not outlive them.
    let last = if daemon.running == Some(true) {
        daemon.lay_down()
    } else {
        Ok(())
    };
    if stop.interrupted() {
        // It ends as Ctrl-C ends any program; nothing is left to do for the error of that.
        drop(signal_hook::low_level::emulate_default_handler(SIGINT));
    }
    last.and(ended)
}

/// What the target is told.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Verb {
    /// Only asked for: the lease is renewed meanwhile, however long the services take. A stop
    /// replaces a start still going on.
    Start,
    /// Waited for: the lease is given up only once the services are gone.
    Stop,
}

fn target(config: &Config, verb: Verb) -> Result<(), Error> {
    let words: &[&str] = match verb {
        Verb::Start => &["systemctl", "--no-block", "start"],
        Verb::Stop => &["systemctl", "stop"],
    };
    let target = config.target.as_str();
    // BUG(port): a start is given as long as a stop. One that systemd takes up later than the
    // lease lasts starts the services beside those of the host that holds it by then, until the
    // round after.
    Call::new(words.iter().copied().chain([target]), SYSTEMCTL)
        .inherit()
        .check()
        .map(|_| ())
        .map_err(|failed| Error::Unplanned(failed.to_string()))
}

struct Daemon {
    lease: Lease,
    /// Whether the target was last started (true) or stopped; None before either.
    running: Option<bool>,
    /// When a host, this one or another, was last seen to hold the lease; 0 for never.
    seen: f64,
}

impl Daemon {
    fn rounds(&mut self, stop: &Stop) -> Result<(), Error> {
        let mut said = 0.0;
        while !stop.asked() {
            let holding = self.lease.step();
            if self.lease.held {
                self.seen = time::now();
            }
            if self.running != Some(holding) {
                // Whatever a start that fails has started is stopped at the end.
                self.running = Some(holding || self.running == Some(true));
                target(
                    &self.lease.config,
                    if holding { Verb::Start } else { Verb::Stop },
                )?;
                self.running = Some(holding);
                said = 0.0;
            }
            if time::now() - said >= PUBLISH_EVERY {
                self.publish(holding);
                said = time::now();
            }
            let interval = self.lease.config.interval;
            let Ok(interval) = u32::try_from(interval) else {
                let why = if interval < 0 {
                    "sleep length must be non-negative"
                } else {
                    "timestamp too large to convert to C _PyTime_t"
                };
                return Err(Error::Unplanned(why.to_owned()));
            };
            stop.sleep(Duration::from_secs(interval.into()));
        }
        Ok(())
    }

    /// Stops the services, then gives the lease up if it is still this host's.
    fn lay_down(&mut self) -> Result<(), Error> {
        let held = self.lease.holding();
        self.lease.forget();
        target(&self.lease.config, Verb::Stop)?;
        self.publish(false);
        if held {
            // Not given up, it runs out by itself.
            drop(self.lease.give_up());
        }
        Ok(())
    }

    /// `deepops_failover_primary` 1 on the host that runs the one-host services, 0 on the others,
    /// and when this host last saw one hold the lease, for `node_exporter`'s textfile collector:
    /// the alerts on what those services do hold off on a host that is not the primary, so where
    /// none is they are all quiet, and this says it. A file that cannot be written is said and
    /// never ends the services.
    fn publish(&self, holding: bool) {
        let Some(path) = &self.lease.config.textfile else {
            return;
        };
        let text = format!(
            "# HELP deepops_failover_primary Whether this host runs the cluster's one-host services.\n\
             # TYPE deepops_failover_primary gauge\n\
             deepops_failover_primary {}\n\
             # HELP deepops_failover_lease_last_success_timestamp_seconds When this host last saw a host hold the lease on the one-host services.\n\
             # TYPE deepops_failover_lease_last_success_timestamp_seconds gauge\n\
             deepops_failover_lease_last_success_timestamp_seconds {}\n",
            i32::from(holding),
            number::truncate(self.seen)
        );
        if let Err(failure) = files::write_textfile(path, &text, None) {
            output::say(&format!("{NAME}: {}: {}", path.display(), words(&failure)));
        }
    }
}
