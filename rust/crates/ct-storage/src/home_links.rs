//! home-links: what programs fill in a person's home (.cache, .local), kept on the host's data
//! disk behind links (`roles/home_links`), so that it can neither fill the system disk nor
//! wait on it.
//!
//! A move copies, then swaps: the content is copied beside the destination (with what that
//! held, the newer of two files kept), what the destination held set aside, the copy renamed
//! into place, the entry renamed aside and replaced
//! by the link, what was written into it meanwhile copied over, and the old directory removed.
//! A move cut short is finished by the next run. Everything in a person's own directories is
//! done as that person: this reads the accounts and the processes as root and makes only
//! ROOT/LOGIN, so no path a person controls can lead root's writes elsewhere.

mod entry;
mod processes;

use std::fmt;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_site::config::{Keys, Kind, require};
use ct_site::people::People;
use ct_sys::exits::{Failure, OK};
use ct_sys::files::{Hold, hold, write_atomic};
use ct_sys::mounts::{MOUNTINFO, Table};
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::{Style, dumps};
use ct_text::text::{repr, strip};
use nix::unistd::User;

use entry::Entry;
use processes::paths_in_use;

const PATH: &str = "/etc/cluster-tools/home-links.json";
/// One run at a time, the timer's or a person's: the lock is this path with .lock.
const LOCK: &str = "/run/home-links";
const KEYS: Keys<'static> = Keys {
    needed: &[
        ("root", Kind::Text),
        ("entries", Kind::List),
        ("textfile", Kind::Text),
    ],
    optional: &[("reserve", Kind::Fraction)],
    retired: &[],
};
/// The part of the data filesystem kept free.
const RESERVE: f64 = 0.05;

struct Config {
    root: PathBuf,
    /// Names in a home, each once.
    entries: Vec<String>,
    textfile: PathBuf,
    reserve: f64,
}

/// What an entry is, or what a run does with it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum State {
    /// A link to its place already.
    Linked,
    /// None there: its directory in the root and the link are made.
    Made,
    /// A directory: what it holds goes to the root, and it becomes the link.
    Moved,
    /// A directory a process uses: a later run moves it.
    Waiting,
    /// A directory the data filesystem has no room for.
    NoRoom,
    /// Left for a person to judge.
    Conflict,
}

const STATES: [State; 6] = [
    State::Linked,
    State::Made,
    State::Moved,
    State::Waiting,
    State::NoRoom,
    State::Conflict,
];

impl fmt::Display for State {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            State::Linked => "linked",
            State::Made => "made",
            State::Moved => "moved",
            State::Waiting => "waiting",
            State::NoRoom => "no_room",
            State::Conflict => "conflict",
        })
    }
}

/// How many entries each state has.
#[derive(Debug, Default)]
struct Counts([i64; STATES.len()]);

impl Counts {
    fn add(&mut self, state: State) {
        let own = STATES.iter().zip(&mut self.0);
        for (_, count) in own.filter(|(each, _)| **each == state) {
            *count += 1;
        }
    }

    fn iter(&self) -> impl Iterator<Item = (State, i64)> {
        STATES.into_iter().zip(self.0)
    }

    fn to_json(&self) -> Json {
        let counts = self.iter().map(|(state, n)| (state.to_string(), n.into()));
        Json::Map(counts.collect())
    }

    /// The metrics of a run that ended now.
    fn metrics(&self) -> String {
        let entries = self
            .iter()
            .map(|(state, count)| format!("home_links_entries{{state=\"{state}\"}} {count}\n"));
        format!(
            "# HELP home_links_entries The entries of people's homes, by what home-links found.\n\
             # TYPE home_links_entries gauge\n\
             {}\
             # HELP home_links_last_success_timestamp_seconds When home-links last ran.\n\
             # TYPE home_links_last_success_timestamp_seconds gauge\n\
             home_links_last_success_timestamp_seconds {}\n",
            entries.collect::<String>(),
            time::seconds_now()
        )
    }
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let map = require(path, KEYS)?;
        let text = |key: &str| map.get(key).map_or("", Json::text);
        let listed = map.get("entries").map_or(&[][..], Json::items);
        let plain = |name: &str| !matches!(name, "" | "." | "..") && !name.contains('/');
        let mut entries: Vec<String> = Vec::new();
        for item in listed {
            match item.as_str().filter(|name| plain(name)) {
                Some(name) if !entries.iter().any(|entry| entry == name) => {
                    entries.push(name.to_owned());
                }
                _ => {
                    return Err(Failure::CannotRun(format!(
                        "{path}: entries: names in a home, each once: {}",
                        Json::List(listed.to_vec()).repr()
                    )));
                }
            }
        }
        let root = text("root");
        if !root.starts_with('/') {
            return Err(Failure::CannotRun(format!(
                "{path}: root: an absolute path: {}",
                repr(root)
            )));
        }
        Ok(Config {
            root: root.into(),
            entries,
            textfile: text("textfile").into(),
            reserve: map
                .get("reserve")
                .and_then(Json::as_float)
                .unwrap_or(RESERVE),
        })
    }
}

/// Whether a run changes anything.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Acting {
    Run,
    Plan,
}

/// Judges every entry of every local home, and acts on each unless it is a plan.
fn apply(config: &Config, people: &[User], acting: Acting) -> Result<Counts, Failure> {
    let mut counts = Counts::default();
    let used = paths_in_use()?;
    for person in people {
        let mounts = table()?;
        // A link from a shared home would lead to this host's disk on every host that mounts it.
        if !mounts.at(&person.dir).is_own() {
            continue;
        }
        for name in &config.entries {
            let entry = Entry {
                config,
                login: &person.name,
                uid: person.uid.as_raw(),
                source: person.dir.join(name),
                place: config.root.join(&person.name).join(name),
            };
            let (mut state, mut detail) = entry.judge(&used, &mounts)?;
            if acting == Acting::Run
                && matches!(state, State::Made | State::Moved)
                && let Err(why) = entry.act(state, person.gid.as_raw())
            {
                state = State::Conflict;
                strip(&format!("failed: {why}")).clone_into(&mut detail);
            }
            counts.add(state);
            if state != State::Linked {
                let line = format!("{}\t{name}\t{state}\t{detail}", person.name);
                output::write(&(ct_text::text::rstrip(&line).to_owned() + "\n"))?;
            }
        }
    }
    Ok(counts)
}

fn table() -> Result<Table, Failure> {
    Table::read().map_err(|error| Failure::file(MOUNTINFO, error))
}

/// The people of this host and its directory with a home on this host's own disk: one on a share is
/// not looked at, as a stat there waits for its file server.
fn people() -> Result<Vec<User>, Failure> {
    let mut people = People::of_host()?.all()?;
    let mounts = table()?;
    people.retain(|User { dir, .. }| dir.is_absolute() && mounts.at(dir).is_own() && dir.is_dir());
    Ok(people)
}

fn sorted_keys(counts: &Counts) -> String {
    let style = Style {
        sort_keys: true,
        ..Style::default()
    };
    dumps(&counts.to_json(), style) + "\n"
}

/// The place of the entries is this host's own: asked before anything is looked at below it, which
/// would wait for a share whose file server is gone.
fn require_root(config: &Config) -> Result<(), Failure> {
    let root = &config.root;
    if table()?.at(root).is_own() && root.is_dir() {
        return Ok(());
    }
    Err(Failure::CannotRun(format!(
        "{}: not a directory on a local filesystem",
        root.display()
    )))
}

fn run(config: &Config) -> Result<(), Failure> {
    require_root(config)?;
    let counts = match hold(Path::new(LOCK), "home-links run", Duration::ZERO)? {
        Hold::Theirs(holder) => {
            return Err(Failure::CannotRun(format!(
                "another run is moving entries: {holder}"
            )));
        }
        Hold::Ours(_held) => apply(config, &people()?, Acting::Run)?,
    };
    write_atomic(&config.textfile, &counts.metrics(), 0o644)?;
    output::write(&sorted_keys(&counts))
}

/// What a run would do, refused where a run is.
fn plan(config: &Config) -> Result<(), Failure> {
    require_root(config)?;
    let counts = apply(config, &people()?, Acting::Plan)?;
    output::write(&sorted_keys(&counts))
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(words: Vec<String>) -> ExitCode {
    let parser = Parser::new(
        "home-links",
        "People's home entries on the data disk, as links.",
        vec![
            Arg::word_or("action", "run").choices(&["run", "plan"]),
            Arg::option(&["--config"]).default(PATH),
        ],
    );
    run_main("home-links", || {
        let given = parser.parse(&words)?;
        let config = Config::load(given.text("config").unwrap_or(PATH))?;
        if given.text("action") == Some("plan") {
            plan(&config)?;
        } else {
            run(&config)?;
        }
        Ok(OK)
    })
}
