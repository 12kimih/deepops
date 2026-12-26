//! The last reply of each kind, read again once it is too old.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Instant;

use ct_slurm::{Kind, Slurm};
use ct_text::chars::is_space;
use ct_text::text::{repr, strip};

/// The `PrivateData` flags that hide from a person what the shared reads hold (slurm.conf(5)).
const PRIVATE_FLAGS: [&str; 3] = ["jobs", "nodes", "partitions"];
/// Seconds the config is taken for the same.
const CONFIG_AGE: f64 = 300.0;
/// The reads that are the same whoever asks.
const SHARED: [Kind; 3] = [Kind::Nodes, Kind::Partitions, Kind::Jobs];

/// A reply as it goes to a client, the same bytes for all who ask.
type Reply = Arc<Vec<u8>>;

/// What Slurm's config says of who may see what.
#[derive(Debug, Clone)]
enum Seen {
    /// Everyone the same.
    ByAll,
    /// Each person their own.
    ByEach,
    /// The config could not be read: the reply that says so.
    Unknown(Reply),
}

/// Something read, and for how many seconds from then it holds.
struct Last<T> {
    read: Instant,
    holds: f64,
    value: T,
}

/// Its lock is held while it is read, so whoever asks meanwhile gets that reading.
type Place<T> = Mutex<Option<Last<T>>>;

pub(super) struct Share {
    slurm: Slurm,
    max_age: f64,
    config: Place<Seen>,
    replies: [Place<Reply>; SHARED.len()],
}

impl Share {
    pub(super) fn new(slurm: Slurm, max_age: f64) -> Self {
        Share {
            slurm,
            max_age,
            config: Mutex::default(),
            replies: Default::default(),
        }
    }

    /// The reply to a request for a kind.
    pub(super) fn answer(&self, kind: &str) -> Reply {
        let mut places = SHARED.iter().zip(&self.replies);
        let Some((&shared, place)) = places.find(|(shared, _)| shared.name() == kind) else {
            return Arc::new(format!("error {} is not a shared read\n", repr(kind)).into_bytes());
        };
        match fresh(&self.config, || self.seen()) {
            Seen::Unknown(reply) => reply,
            Seen::ByEach => Arc::new(b"private\n".to_vec()),
            Seen::ByAll => fresh(place, || (self.read(shared), self.max_age)),
        }
    }

    fn seen(&self) -> (Seen, f64) {
        match self.slurm.run(&["scontrol", "show", "config"]) {
            Ok(config) if hides(&config) => (Seen::ByEach, CONFIG_AGE),
            Ok(_) => (Seen::ByAll, CONFIG_AGE),
            Err(error) => (Seen::Unknown(failed(&error)), self.max_age),
        }
    }

    fn read(&self, kind: Kind) -> Reply {
        match self.slurm.run(kind.query().command) {
            Ok(text) => Arc::new([b"ok\n", text.as_bytes()].concat()),
            Err(error) => failed(&error),
        }
    }
}

fn failed(error: &ct_slurm::Error) -> Reply {
    Arc::new(format!("error {error}\n").into_bytes())
}

/// The value that was read last while it holds, else what is read now with how long that holds.
fn fresh<T: Clone>(place: &Place<T>, read: impl FnOnce() -> (T, f64)) -> T {
    // A thread that panicked ended the process; there is no half-made reading.
    let mut last = place.lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(last) = &*last
        && last.read.elapsed().as_secs_f64() < last.holds
    {
        return last.value.clone();
    }
    let (value, holds) = read();
    *last = Some(Last {
        read: Instant::now(),
        holds,
        value: value.clone(),
    });
    value
}

/// Whether the config (`scontrol show config`) hides from a person what the shared reads hold.
fn hides(config: &str) -> bool {
    let flags = private_data(config).unwrap_or_default();
    flags
        .split(',')
        .map(|flag| strip(flag).to_lowercase())
        .any(|flag| PRIVATE_FLAGS.contains(&flag.as_str()))
}

/// The value of the first line that sets `PrivateData`.
fn private_data(config: &str) -> Option<&str> {
    let mut rest = config;
    loop {
        if let Some(value) = rest
            .strip_prefix("PrivateData")
            .and_then(|after| after.trim_start_matches(is_space).strip_prefix('='))
        {
            // BUG(port): blanks after the sign go on over the end of the line, so a setting
            // without a value takes the next line for one.
            return value.trim_start_matches(is_space).split('\n').next();
        }
        rest = rest.split_once('\n')?.1;
    }
}
