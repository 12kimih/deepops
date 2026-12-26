//! One host's view of the lease: whether it may run the services now.

use std::time::{Duration, Instant};

use ct_state::TIMEOUT;

use super::MARGIN;
use super::config::Config;
use super::sql;

/// What a statement gets when nothing is left of the lease.
const SOON: Duration = Duration::from_secs(1);

pub(super) struct Lease {
    pub(super) config: Config,
    /// This host runs the services until then; None while it may not.
    until: Option<Instant>,
    /// Whether the database named a holder, this host or another, in the last round.
    pub(super) held: bool,
}

impl Lease {
    pub(super) fn new(config: Config) -> Self {
        Lease {
            config,
            until: None,
            held: false,
        }
    }

    /// One round: whether this host holds the lease with time to stop before it runs out. A
    /// database that does not answer, or answers nonsense, keeps what was held until then, and
    /// is waited for no longer (a second at least).
    pub(super) fn step(&mut self) -> bool {
        // The lease is counted from before the question: the answer's way back is lost time.
        let asked = Instant::now();
        let left = self
            .until
            .map(|until| until.saturating_duration_since(asked));
        let patience = left
            .filter(|left| !left.is_zero())
            .map_or(TIMEOUT, |left| left.max(SOON).min(TIMEOUT));
        let statement = sql::step(&self.config);
        self.held = false;
        // BUG(port): why the database gave no answer is said to nobody, so the journal of a host
        // whose services stopped with the lease does not say why.
        if let Ok(rows) = self.config.sql(&statement, patience)
            && let Ok(held) = sql::read(&rows)
        {
            self.held = !held.holder.is_empty() && held.left > 0;
            let ours = held.holder == self.config.host;
            self.until = if ours {
                self.end(asked, held.left)
            } else {
                None
            };
        }
        self.holding()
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
