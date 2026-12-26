//! What people leave behind on a login node over time, told apart from what they keep running
//! on purpose, each kind judged by a rule of its own.
//!
//! A login node is where people keep work running after they log out: a tmux session, a `nohup`
//! launcher, an `srun` that waits for its job. logind's own switches would end all of it at
//! logout, so they stay off, and each process is judged by what can be seen of it: logind's
//! sessions (who is logged in now), the process tree, the process's state and the CPU its tree
//! used over time.
//!
//! Never judged by a tree: one with a Slurm client in it (the job is the work), the user
//! manager's (logind stops it after the last session) and the processes of an sshd session. On
//! the first run a host knows nothing, so every span starts then, never earlier.
//!
//! On report everything is found, published and said once; nothing is signalled. On enforce the
//! processes found are ended, each judged again first, the owner's presence asked again just
//! before.

mod editors;
mod judge;
pub(crate) mod processes;
mod run;
mod sessions;
mod state;

use std::fmt;

use ct_site::config::Error as ConfigError;
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;
use indexmap::IndexMap;

use crate::settings::Settings;
pub(crate) use judge::Found;
pub(crate) use run::{end_login, labels, published, run, series, unsaved};
pub(crate) use state::Moment;

pub(crate) const RULE: &str = "login-leftovers";

/// Why a process is a leftover.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub(crate) enum Kind {
    /// Of someone whose login has ended, by the roster.
    Former,
    /// Stopped (Ctrl-Z) for long, outside the trees kept on purpose.
    Stopped,
    /// An editor's or a notebook's server nobody used.
    Ide,
    /// A multiplexer's server without a client.
    Multiplexer,
    /// A tree of someone with no login, that uses no CPU.
    Idle,
    /// One that has exited and that its parent has not reaped: nothing ends it but its parent.
    Zombie,
    /// In uninterruptible sleep: no signal ends it. Reported to the administrators only.
    Stuck,
}

impl Kind {
    /// The kinds a site sets a mode for.
    const SET: [Kind; 6] = [
        Kind::Former,
        Kind::Stopped,
        Kind::Ide,
        Kind::Multiplexer,
        Kind::Idle,
        Kind::Zombie,
    ];

    /// Whether it rests on the owner being away.
    fn is_absence(self) -> bool {
        matches!(self, Kind::Ide | Kind::Multiplexer | Kind::Idle)
    }

    fn name(self) -> &'static str {
        match self {
            Kind::Former => "former",
            Kind::Stopped => "stopped",
            Kind::Ide => "ide",
            Kind::Multiplexer => "multiplexer",
            Kind::Idle => "idle",
            Kind::Zombie => "zombie",
            Kind::Stuck => "stuck",
        }
    }
}

impl fmt::Display for Kind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.name())
    }
}

/// How long each kind waits, in seconds, and the CPU below which a tree is idle.
#[derive(Debug, Clone, Copy)]
struct Thresholds {
    zombie: f64,
    stuck: f64,
    stopped: f64,
    ide: f64,
    idle: f64,
    multiplexer: f64,
    /// In percent of one CPU.
    cpu: f64,
}

/// The rule's part of the config.
#[derive(Debug, Clone)]
pub(crate) struct Config {
    modes: IndexMap<Kind, Mode>,
    thresholds: Thresholds,
    state: String,
    people: (i64, i64),
    /// The day each login ended ("YYYY-MM-DD"), by uid.
    ended_logins: Map,
    loginctl: String,
}

const HOUR: f64 = 3600.0;
const KEYS: [&str; 3] = ["modes", "state", "people_uids"];
/// Each threshold as the config has it, its default, and the seconds of one.
const THRESHOLDS: [(&str, f64, f64); 7] = [
    ("zombie_minutes", 60.0, 60.0),
    ("stuck_minutes", 30.0, 60.0),
    ("stopped_hours", 72.0, HOUR),
    ("ide_hours", 12.0, HOUR),
    ("idle_hours", 24.0, HOUR),
    ("multiplexer_days", 30.0, 24.0 * HOUR),
    ("cpu_percent", 1.0, 1.0),
];

/// What a section of the config is checked for.
pub(crate) struct Section<'a> {
    pub(crate) config: &'a Map,
    /// The config's path, and the section's name in it.
    pub(crate) place: &'a str,
    pub(crate) name: &'a str,
}

impl Section<'_> {
    pub(crate) fn wrong(&self, what: &str) -> Failure {
        let error = ConfigError::Wrong {
            path: self.place.to_owned(),
            what: format!("{}{what}", self.name),
        };
        error.into()
    }

    pub(crate) fn text(&self, key: &str) -> Result<&str, Failure> {
        let value = self.config.get(key).and_then(Json::as_str);
        value.ok_or_else(|| self.wrong(&format!(".{key} is needed (str)")))
    }

    pub(crate) fn list(&self, key: &str) -> Result<&[Json], Failure> {
        match self.config.get(key) {
            Some(Json::List(items)) => Ok(items),
            _ => Err(self.wrong(&format!(".{key} is needed (list)"))),
        }
    }

    pub(crate) fn map(&self, key: &str) -> Result<&Map, Failure> {
        let value = self.config.get(key).and_then(Json::as_map);
        value.ok_or_else(|| self.wrong(&format!(".{key} is needed (dict)")))
    }

    /// Refuses a key that is none of the known, and modes of other kinds than these.
    pub(crate) fn only(&self, known: &[&str], modes: &Map, kinds: &[&str]) -> Result<(), Failure> {
        let mut unknown: Vec<&str> = self
            .config
            .keys()
            .filter(|key| !known.contains(key))
            .collect();
        unknown.sort_unstable();
        let whole = modes.len() == kinds.len() && kinds.iter().all(|kind| modes.contains_key(kind));
        if unknown.is_empty() && whole {
            return Ok(());
        }
        let named = if unknown.is_empty() {
            "modes".to_owned()
        } else {
            unknown.join(", ")
        };
        Err(self.wrong(&format!(
            ": modes of {}, no other key ({named})",
            kinds.join(", ")
        )))
    }

    /// A positive number, or its default.
    pub(crate) fn number(&self, key: &str, default: f64) -> Result<f64, Failure> {
        let Some(value) = self.config.get(key) else {
            return Ok(default);
        };
        let number = match value {
            Json::Bool(_) => None,
            value => value.as_float(),
        };
        number
            // NaN is not "at most zero" either.
            .filter(|number| *number > 0.0 || number.is_nan())
            .ok_or_else(|| {
                self.wrong(&format!(
                    ".{key} is a positive number, not {}",
                    value.repr()
                ))
            })
    }

    pub(crate) fn mode(&self, kind: &str, value: &Json) -> Result<Mode, Failure> {
        let name = format!("{}.modes.{kind}", self.name);
        Mode::read(value, &name, self.place, Allowed::Any)
    }

    fn settings<'s>(&'s self, prefix: &'s str) -> Settings<'s> {
        Settings {
            path: self.place,
            prefix,
            map: self.config,
        }
    }

    /// The first and the last number of the people.
    pub(crate) fn people(&self) -> Result<(i64, i64), Failure> {
        let prefix = format!("{}.", self.name);
        self.settings(&prefix).people("people_uids")
    }

    /// A list of texts, none where the key is absent.
    pub(crate) fn texts(&self, key: &str) -> Result<Vec<String>, Failure> {
        let prefix = format!("{}.", self.name);
        self.settings(&prefix).texts(key)
    }
}

impl Config {
    /// The section of a config, checked: each kind's mode, the thresholds with their defaults.
    pub(crate) fn read(config: &Map, place: &str) -> Result<Self, Failure> {
        let section = Section {
            config,
            place,
            name: "login_leftovers",
        };
        let modes = section.map("modes")?;
        let state = section.text("state")?.to_owned();
        section.list("people_uids")?;
        let known: Vec<&str> = KEYS
            .into_iter()
            .chain(THRESHOLDS.map(|(key, ..)| key))
            .chain(["ended_logins", "loginctl"])
            .collect();
        section.only(&known, modes, &Kind::SET.map(Kind::name))?;
        let kinds = modes.iter().filter_map(|(name, value)| {
            let kind = Kind::SET.into_iter().find(|kind| kind.name() == name)?;
            Some(section.mode(name, value).map(|mode| (kind, mode)))
        });
        let modes = kinds.collect::<Result<_, _>>()?;
        let mut seconds = [0.0; THRESHOLDS.len()];
        for (into, (key, default, unit)) in seconds.iter_mut().zip(THRESHOLDS) {
            *into = section.number(key, default)? * unit;
        }
        let ended_logins = match config.get("ended_logins") {
            None => Map::new(),
            Some(Json::Map(days)) => days.clone(),
            Some(_) => return Err(section.wrong(".ended_logins is {uid: day}")),
        };
        let is_day = |(_, day): (_, &Json)| matches!(day, Json::Str(_) | Json::Null);
        if !ended_logins.iter().all(is_day) {
            return Err(section.wrong(".ended_logins is {uid: day}, each a text"));
        }
        let loginctl = section.settings("login_leftovers.").text("loginctl")?;
        let [zombie, stuck, stopped, ide, idle, multiplexer, cpu] = seconds;
        Ok(Config {
            modes,
            thresholds: Thresholds {
                zombie,
                stuck,
                stopped,
                ide,
                idle,
                multiplexer,
                cpu,
            },
            state,
            people: section.people()?,
            ended_logins,
            loginctl: loginctl.unwrap_or_else(|| "loginctl".to_owned()),
        })
    }

    /// A kind's mode; what has none is told alone.
    fn mode(&self, kind: Kind) -> Mode {
        self.modes.get(&kind).copied().unwrap_or(Mode::Report)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings::refused;

    #[test]
    fn a_rule_of_the_wrong_shape_is_refused() {
        let load = |path: &str| {
            let config = ct_site::config::read(path)?;
            Config::read(&config, path)
        };
        let config = |rest: &str| {
            let kinds = Kind::SET.map(|kind| format!(r#""{kind}": "enforce""#));
            let modes = kinds.join(", ");
            refused(
                &format!(r#"{{"modes": {{{modes}}}, "state": "/x", {rest}}}"#),
                load,
            )
        };
        let people = r#""people_uids": [1000, 60000]"#;
        for (rest, said) in [
            (
                r#""people_uids": [1000]"#.to_owned(),
                "people_uids is [first, last]",
            ),
            (
                r#""people_uids": [1000, "x"]"#.to_owned(),
                "people_uids is [first, last]",
            ),
            (
                r#""people_uids": 5"#.to_owned(),
                "people_uids is needed (list)",
            ),
            (
                format!(r#"{people}, "ended_logins": ["2001"]"#),
                "ended_logins is {uid: day}",
            ),
            (
                format!(r#"{people}, "ended_logins": {{"2001": 20261226}}"#),
                "ended_logins is {uid: day}, each a text",
            ),
            (
                format!(r#"{people}, "loginctl": 5"#),
                "loginctl: 5 is not a text",
            ),
        ] {
            assert_eq!(config(&rest), format!("CONFIG: login_leftovers.{said}"));
        }
    }
}
