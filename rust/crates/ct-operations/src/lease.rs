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
//! up past that moment: a statement and the start of the target get no more time than is left
//! until then, and the services' own start is not waited for. Stopping the daemon stops them and
//! gives the lease up.
//!
//! That the lease is another's does not say that the services are gone: they take their time to
//! stop. So the host that starts them writes that down first, and takes it away once it saw every
//! one of them ended. The next holder waits for that, and for no longer than the time written
//! with it, past the lease: the longest a service of the target gives itself to stop, and what
//! [`end`] takes around it. Within that the services of a host that was cut off have ended, by
//! SIGKILL where they did not end by themselves.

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
use ct_sys::proc::{Call, Failed, How};
use ct_sys::{files, output, signals, time};
use ct_text::number;
use ct_text::text::{repr, strip, words as split};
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
/// For each of systemd's own answers on the way to an end, and the word to the other hosts.
const STEP: Duration = Duration::from_secs(5);
/// For the end of what was killed.
const KILLED: Duration = Duration::from_secs(10);
/// All of [`end`] but what the services give themselves, in seconds: two questions, the stop's own
/// answer, the kill, and the end after it. It begins up to a second and an interval after the
/// moment it was due, which [`MARGIN`] covers.
const AROUND: f64 = 30.0;
/// What a service gets that gives itself no end: with none here either, the services would wait
/// for ever after a host that lost its power.
const ENDLESS: f64 = 300.0;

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
            Arg::word("action").choices(&["run", "end", "status"]),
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
    if given.text("action") == Some("end") {
        let own = own_seconds(&config.target)?;
        end(&config.target, own)?;
        Lease::new(config, own).ended();
        return Ok(OK);
    }
    if given.text("action") == Some("run") {
        // A daemon that was killed left the services running, on a lease that runs out; and a
        // database that does not answer ends this one at its first statement.
        let own = own_seconds(&config.target)?;
        end(&config.target, own)?;
        for statement in sql::SCHEMA {
            config.sql(statement, TIMEOUT).map_err(Error::Unplanned)?;
        }
        run(config, own)?;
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
    /// Ctrl-C, which also ends the program as it does by default.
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

    /// Waits a time, or until a stop is asked for.
    fn sleep(&self, time: Duration) {
        let until = Instant::now() + time;
        while !self.asked() {
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break;
            }
            // Nothing to watch: only the time and a signal end it, and both are looked at here.
            _ = poll(&mut [], signals::milliseconds(left));
        }
    }
}

/// The daemon: a round each interval; the target follows the lease until a signal ends it. `own` is
/// what its services give themselves to stop, by which it stops them for as long as it runs.
fn run(config: Config, own: f64) -> Result<(), Error> {
    let stop = Stop::catch()?;
    let mut daemon = Daemon {
        lease: Lease::new(config, own),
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

/// A line for the journal.
fn say(why: &str) {
    output::say(&format!("{NAME}: {why}"));
}

/// Asks for the start of a target within what is left of the lease: one that systemd takes up
/// after it ran beside the services of the next holder. It is only asked for: the lease is renewed
/// meanwhile, however long the services take. A stop replaces a start still going on.
fn begin(target: &str, left: Duration) -> Result<(), Error> {
    let start = ["systemctl", "--no-block", "start", target];
    done(Call::new(start, left.max(Duration::from_secs(1))).inherit())
}

/// A property of each of some units, a line each, as systemctl shows it.
fn shown(property: &str, units: &[&str]) -> Result<String, Error> {
    let property = format!("--property={property}");
    let show = ["systemctl", "show", &property, "--value"].into_iter();
    let shown = Call::new(show.chain(units.iter().copied()), STEP).check();
    let shown = shown.map_err(|failed| Error::Unplanned(failed.to_string()))?;
    Ok(shown.text().stdout)
}

/// The units that stop with a target.
fn parts(target: &str) -> Result<String, Error> {
    shown("ConsistsOf", &[target])
}

/// The longest a service that is part of a target gives itself to stop: after that systemd kills
/// it. slurmdbd shuts down cleanly, "waiting for in-progress rollups to finish", and nothing says
/// how long that may take, so what its unit has counts.
fn own_seconds(target: &str) -> Result<f64, Error> {
    let units = parts(target)?;
    let units = split(&units);
    if units.is_empty() {
        return Ok(0.0);
    }
    // A timer has none.
    let spans = shown("TimeoutStopUSec", &units)?;
    let mut longest = 0.0_f64;
    for span in spans.split('\n').filter(|span| !strip(span).is_empty()) {
        longest = longest.max(seconds(span)?);
    }
    Ok(longest)
}

/// A time span as systemctl writes one ("1min 30s"), in seconds.
fn seconds(span: &str) -> Result<f64, Error> {
    if strip(span) == "infinity" {
        return Ok(ENDLESS);
    }
    let mut sum = 0.0;
    for part in split(span) {
        let unit = part.trim_start_matches(|c: char| c.is_ascii_digit() || c == '.');
        let number = part.strip_suffix(unit).and_then(number::parse_float);
        let each = match unit {
            "us" => 1e-6,
            "ms" => 1e-3,
            "s" => 1.0,
            "min" => 60.0,
            "h" => 3600.0,
            "d" => 86400.0,
            "w" => 604_800.0,
            "month" => 2_629_800.0,
            "y" => 31_557_600.0,
            _ => return Err(Error::Unplanned(repr(unit))),
        };
        sum += number.unwrap_or_default() * each;
    }
    Ok(sum)
}

/// Stops a target and what is part of it, and returns once all of it is gone, within what its
/// services give themselves ([`own_seconds`], as told to the other hosts) and [`AROUND`]; else it
/// fails. Each unit is named: systemctl waits for the units it is given alone, and a target is
/// gone at once, its services still stopping behind it. What does not end in its time is killed,
/// by systemd or here.
fn end(target: &str, own: f64) -> Result<(), Error> {
    let units = parts(target)?;
    let units = split(&units);
    let stop = |time| {
        let words = ["systemctl", "stop", target].into_iter();
        Call::new(words.chain(units.iter().copied()), time).inherit()
    };
    let patience = Duration::try_from_secs_f64(own)
        .unwrap_or(Duration::MAX)
        .saturating_add(STEP);
    match stop(patience).check() {
        Ok(_) => return Ok(()),
        Err(Failed {
            how: How::Timeout(_),
            ..
        }) => {}
        Err(failed) => return Err(Error::Unplanned(failed.to_string())),
    }
    say(&format!(
        "{target}: not stopped in {:.0} s: killed",
        patience.as_secs_f64()
    ));
    let kill = ["systemctl", "kill", "--signal=SIGKILL"].into_iter();
    // One of them that is gone already has nothing to kill, which is no failure.
    match Call::new(kill.chain(units.iter().copied()), STEP)
        .inherit()
        .check()
    {
        Ok(_)
        | Err(Failed {
            how: How::Ended(_), ..
        }) => {}
        Err(failed) => return Err(Error::Unplanned(failed.to_string())),
    }
    done(stop(KILLED))
}

fn done(call: Call) -> Result<(), Error> {
    call.check()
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
                if holding {
                    begin(&self.lease.config.target, self.lease.left())?;
                } else {
                    end(&self.lease.config.target, self.lease.own)?;
                    self.lease.ended();
                }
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
        end(&self.lease.config.target, self.lease.own)?;
        self.lease.ended();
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
            say(&format!("{}: {}", path.display(), words(&failure)));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Stop;
    use std::sync::Arc;
    use std::sync::atomic::Ordering;
    use std::time::{Duration, Instant};

    /// A shutdown waited for the rest of the round before the services were stopped.
    #[test]
    fn a_stop_ends_the_wait() {
        let stop = Stop {
            asked: Arc::default(),
            interrupted: Arc::default(),
        };
        stop.asked.store(true, Ordering::Relaxed);
        let began = Instant::now();
        stop.sleep(Duration::from_secs(60));
        assert!(began.elapsed() < Duration::from_secs(30));
    }
}
