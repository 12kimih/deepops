//! When a person is told, for every tool that tells people something.
//!
//! A person is told once of each thing, by its [`Kind`]. An action (a program ended, a job
//! cancelled): once, in one message per person per run. A state (new logins refused, a hard limit
//! reached): once at its start, and again only after it cleared. An event with a date: once.
//! Nothing is told again while it lasts, and nothing comes at a warning level.
//!
//! A removal waits for a notice that reached its person ([`When::Delivered`]); any other measure
//! waits on none. Whether a person is told at all is the cluster's one switch ([`Medium`]);
//! whether a notice is made is another question ([`Medium::makes`]), since the administrators may
//! keep a record of what people would have been told.

use std::collections::HashSet;
use std::fmt;

use ct_site::config::Error as ConfigError;
use ct_text::Json;
use ct_text::json::Map;

use crate::slack::{Error, Tells, Undelivered};
use crate::tables::KINDS;

/// How long a state's condition stays absent before it has cleared, in seconds: every alert's
/// `keep_firing_for`.
pub const CLEARED: f64 = 900.0;

/// What a notice is of.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Action,
    State,
    Event,
}

/// What a kind of notice is of; None for a word that is none.
pub fn kind(name: &str) -> Option<Kind> {
    let found = KINDS.iter().find(|(own, _)| *own == name);
    found.map(|&(_, kind)| kind)
}

/// How the cluster tells a person of a rule.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Medium {
    Slack,
    /// Nobody is told: the published policy is the notice.
    None,
}

impl fmt::Display for Medium {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Medium::Slack => "slack",
            Medium::None => "none",
        })
    }
}

impl Medium {
    /// The medium a setting names; `place` is the config's path.
    pub fn read(value: &Json, place: &str) -> Result<Self, ConfigError> {
        match value.as_str() {
            Some("slack") => Ok(Medium::Slack),
            Some("none") => Ok(Medium::None),
            _ => Err(ConfigError::Wrong {
                path: place.to_owned(),
                what: format!("notify_medium is one of slack, none, not {}", value.repr()),
            }),
        }
    }

    /// Whether anyone is told, as a client is made with it.
    pub fn tells(self) -> Tells {
        match self {
            Medium::Slack => Tells::People,
            Medium::None => Tells::Nobody,
        }
    }

    /// Whether a notice is made at all: someone is told, or the administrators keep a record.
    pub fn makes(self, record: bool) -> bool {
        self == Medium::Slack || record
    }
}

/// When a notice counts as given.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum When {
    /// Once it was tried: a measure that follows it never waits on a message nobody got.
    Tried,
    /// Once it reached the person.
    Delivered,
}

/// Where a notice is recorded: the time of its first try (or delivery) by its key, and why nobody
/// got it, until a retry does. Both are the caller's, saved before a later run may act.
#[derive(Debug)]
pub struct Mark<'a> {
    pub key: &'a str,
    pub times: &'a mut Map,
    pub missed: &'a mut Map,
}

/// Tries a notice and records it; the error of one nobody got. The one place a notice counts as
/// tried. Without a token nothing is sent, and it is recorded as tried and missed. A dry run
/// records nothing: it tried nothing.
pub fn attempt(
    marks: &mut [Mark<'_>],
    now: &Json,
    send: Option<&mut dyn FnMut() -> Result<(), Error>>,
    when: When,
) -> Option<Error> {
    let tried = match send {
        Some(send) => send(),
        None => Err(Error::NotDelivered {
            said: "no Slack token: nobody is told".to_owned(),
            why: Undelivered::Off,
        }),
    };
    let error = tried.err();
    let code = error.as_ref().and_then(Error::code);
    if code == Some(Undelivered::DryRun.code()) {
        return error;
    }
    for Mark { key, times, missed } in marks {
        let counts = error.is_none() || when == When::Tried;
        if counts && told_at(times, key).is_none() {
            times.insert(*key, now.clone());
        }
        match &error {
            None => _ = missed.remove(key),
            Some(_) if code == Some(Undelivered::Off.code()) => {
                missed.insert(*key, Undelivered::Off.code().into());
            }
            Some(error) => _ = missed.insert(*key, error.to_string().into()),
        }
    }
    error
}

/// The time of a key's last notice; None for never, and for a damaged entry.
pub fn told_at(told: &Map, key: &str) -> Option<f64> {
    told.get(key).and_then(Json::as_float)
}

/// How long the record of a notice stands once its key is gone.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Memory {
    /// The seconds after which a key that is gone is forgotten; None keeps it for good.
    pub clear: Option<f64>,
    /// Each key still there is marked seen now, so that the seconds count from when it went (a
    /// state), not from its notice (an event).
    pub seen: bool,
}

/// The keys to tell of this run, in the order given: those without a record. The record is brought
/// up to date.
pub fn due<'a>(current: &[&'a str], told: &mut Map, now: &Json, memory: Memory) -> Vec<&'a str> {
    let time = now.as_float().unwrap_or(0.0);
    let here: HashSet<&str> = current.iter().copied().collect();
    let gone: Vec<String> = told
        .keys()
        .filter(|key| !here.contains(key))
        .filter(|key| {
            told_at(told, key).is_none_or(|at| memory.clear.is_some_and(|clear| time - at >= clear))
        })
        .map(str::to_owned)
        .collect();
    for key in gone {
        told.remove(&key);
    }
    let is_told = |told: &Map, key: &str| told_at(told, key).is_some();
    let due = current.iter().copied().filter(|key| !is_told(told, key));
    let due = due.collect();
    if memory.seen {
        for key in current {
            if is_told(told, key) {
                told.insert(*key, now.clone());
            }
        }
    }
    due
}
