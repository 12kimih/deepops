//! One host's view of the lease: whether it may run the services now.

use std::time::{Duration, Instant};

use ct_state::TIMEOUT;

use super::config::Config;
use super::sql::{self, Held};
use super::{AROUND, MARGIN, STEP, say};

/// What a statement gets when nothing is left of the lease.
const SOON: Duration = Duration::from_secs(1);

pub(super) struct Lease {
    pub(super) config: Config,
    /// How long the services give themselves to stop, in seconds.
    pub(super) own: f64,
    /// This host runs the services until then; None while it may not.
    until: Option<Instant>,
    /// Whether the database named a holder, this host or another, in the last round.
    pub(super) held: bool,
    /// Whether it gave no answer then.
    silent: bool,
    /// The host whose services must end before this one's start, "" for none.
    waits_for: String,
}

impl Lease {
    pub(super) fn new(config: Config, own: f64) -> Self {
        Lease {
            config,
            own,
            until: None,
            held: false,
            silent: false,
            waits_for: String::new(),
        }
    }

    /// One round: whether this host holds the lease with time to stop before it runs out. A
    /// database that does not answer, or answers nonsense, keeps what was held until then, and
    /// is waited for no longer (a second at least). A lease this host holds while another's
    /// services may still be running is kept, and nothing is started.
    pub(super) fn step(&mut self) -> bool {
        // The lease is counted from before the question: the answer's way back is lost time.
        let asked = Instant::now();
        let left = self
            .until
            .map(|until| until.saturating_duration_since(asked));
        let patience = left
            .filter(|left| !left.is_zero())
            .map_or(TIMEOUT, |left| left.max(SOON).min(TIMEOUT));
        let statement = sql::step(&self.config, self.own + AROUND);
        self.held = false;
        let answer = self.config.sql(&statement, patience);
        match answer.and_then(|rows| sql::read(&rows).map_err(|error| error.to_string())) {
            Ok(held) => self.heard(asked, &held),
            Err(why) => {
                if !self.silent {
                    say(&format!("the database gives no answer: {why}"));
                }
                self.silent = true;
            }
        }
        self.holding()
    }

    /// Takes an answer to a question of that moment.
    fn heard(&mut self, asked: Instant, held: &Held) {
        if self.silent {
            say("the database answers again");
        }
        self.silent = false;
        self.held = !held.holder.is_empty() && held.left > 0;
        let ours = held.holder == self.config.host;
        let waits = ours && held.running != self.config.host;
        let running = if waits { held.running.as_str() } else { "" };
        if !running.is_empty() && running != self.waits_for {
            say(&format!(
                "holds the lease, and waits until the services of {running} have ended"
            ));
        }
        running.clone_into(&mut self.waits_for);
        self.until = if ours && !waits {
            self.end(asked, held.left)
        } else {
            None
        };
    }

    /// What is left of the time this host may run the services.
    pub(super) fn left(&self) -> Duration {
        self.until.map_or(Duration::ZERO, |until| {
            until.saturating_duration_since(Instant::now())
        })
    }

    /// Tells the other hosts that the services here are gone. Unsaid, they wait for the time
    /// written before.
    pub(super) fn ended(&self) {
        if let Err(why) = self.config.sql(&sql::ended(&self.config.host), STEP) {
            say(&format!(
                "the other hosts were not told that the services ended here: {why}"
            ));
        }
    }

    /// When a lease of so many milliseconds is to be laid down, None for one too short to take.
    fn end(&self, asked: Instant, left: i64) -> Option<Instant> {
        let margin = MARGIN
            .saturating_mul(self.config.interval)
            .saturating_mul(1000);
        let ours = left.saturating_sub(margin);
        let ours = u64::try_from(ours).ok().filter(|&time| time > 0)?;
        asked.checked_add(Duration::from_millis(ours))
    }

    pub(super) fn holding(&self) -> bool {
        self.until.is_some_and(|until| Instant::now() < until)
    }

    /// Holds nothing from here on.
    pub(super) fn forget(&mut self) {
        self.until = None;
    }

    /// Gives the lease up in the database, if it is this host's there.
    pub(super) fn give_up(&mut self) -> Result<(), String> {
        self.forget();
        self.config
            .sql(&sql::give_up(&self.config.host), TIMEOUT)
            .map(|_| ())
    }
}
