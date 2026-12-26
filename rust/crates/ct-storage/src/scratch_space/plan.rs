//! The plan: every unit with its removal date, kept from run to run in the state file.

use ct_site::enforcement::Mode;
use ct_sys::files::Identity;
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};
use ct_text::number::{float, general};
use ct_text::text::of_file;
use indexmap::IndexMap;
use nix::sys::statvfs::statvfs;

use super::config::Config;
use super::walk::{Found, parent_of};
use super::{DAY, say};
use crate::amount::total;
use crate::fault::Error;
use crate::names;

/// The layout of the state file: 2 since the cleanup removes by unit, 3 since a unit is listed
/// before it has a date.
const VERSION: i64 = 3;

/// What happened to a unit since it has its date.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Mark {
    /// The first notice that reached its owner since.
    Told,
    /// Its date was moved for a running job, once only.
    Deferred,
}

impl Mark {
    fn key(self) -> &'static str {
        match self {
            Mark::Told => "told",
            Mark::Deferred => "deferred",
        }
    }
}

/// A unit in the plan.
#[derive(Debug, Clone, PartialEq)]
pub(super) struct Entry {
    pub(super) user: String,
    pub(super) bytes: i64,
    pub(super) files: i64,
    /// When it was last used.
    pub(super) used: f64,
    /// None for one the walk did not reach: it cannot go until a walk sees it again.
    pub(super) identity: Option<Identity>,
    pub(super) directory: bool,
    /// The removal date; None for a unit listed without one.
    pub(super) due: Option<f64>,
    /// When it got that date.
    pub(super) dated: Option<f64>,
    since: f64,
    /// What happened when, in that order.
    marks: Vec<(Mark, f64)>,
}

impl Entry {
    pub(super) fn mark(&self, mark: Mark) -> Option<f64> {
        let found = self.marks.iter().find(|(own, _)| *own == mark);
        found.map(|&(_, at)| at)
    }

    pub(super) fn set(&mut self, mark: Mark, at: f64) {
        match self.marks.iter_mut().find(|(own, _)| *own == mark) {
            Some((_, own)) => *own = at,
            None => self.marks.push((mark, at)),
        }
    }

    pub(super) fn forget(&mut self, mark: Mark) {
        self.marks.retain(|(own, _)| *own != mark);
    }

    /// When its one deferral was, None for none.
    pub(super) fn deferred(&self) -> Option<f64> {
        self.mark(Mark::Deferred).filter(|&at| at != 0.0)
    }

    fn json(&self) -> Json {
        let identity = self.identity.map(|identity| {
            let number =
                |n: u64| i64::try_from(n).map_or_else(|_| Json::Big(n.to_string()), Json::Int);
            Json::List(vec![
                number(identity.device),
                number(identity.inode),
                Json::Int(identity.owner.into()),
            ])
        });
        let mut map: Map = [
            ("user", self.user.as_str().into()),
            ("bytes", self.bytes.into()),
            ("files", self.files.into()),
            ("used", self.used.into()),
            ("ident", identity.into()),
            ("dir", self.directory.into()),
            ("due", self.due.into()),
            ("dated", self.dated.into()),
            ("since", self.since.into()),
        ]
        .into_iter()
        .collect();
        map.extend(self.marks.iter().map(|&(mark, at)| (mark.key(), at.into())));
        Json::Map(map)
    }

    /// An entry of a plan before; None for one that is none.
    fn read(from: &Json) -> Option<Self> {
        let map = from.as_map()?;
        let marks = map.iter().filter_map(|(key, value)| {
            let mark = [Mark::Told, Mark::Deferred]
                .into_iter()
                .find(|mark| mark.key() == key)?;
            Some((mark, value.as_float()?))
        });
        Some(Entry {
            user: from.get("user").as_str()?.to_owned(),
            bytes: from.get("bytes").as_int().unwrap_or(0),
            files: from.get("files").as_int().unwrap_or(1),
            used: from.get("used").as_float().unwrap_or(0.0),
            identity: None,
            directory: from.get("dir").as_bool()?,
            due: from.get("due").as_float(),
            dated: from.get("dated").as_float(),
            since: from.get("since").as_float()?,
            marks: marks.collect(),
        })
    }
}

/// Every unit by its path, in the order the walk met them.
pub(super) type Plan = IndexMap<String, Entry>;

/// The plan of the run before.
#[derive(Debug, Clone, Default)]
pub(super) struct State {
    /// The mode it was made on; None for one that says none.
    mode: Option<String>,
    due: Plan,
    /// It is an older cleanup's, which judged otherwise.
    older: bool,
}

impl State {
    pub(super) fn load(path: &str) -> Result<Self, Error> {
        let broken = |why: String| Error::Broken(format!("{path}: {why}"));
        let bytes = match std::fs::read(names::path(path)) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                return Ok(State::default());
            }
            Err(error) => return Err(broken(Error::at(path, error).to_string())),
        };
        let text = of_file(bytes).map_err(|error| broken(error.to_string()))?;
        let state =
            json::parse(&names::from_json(&text)).map_err(|error| broken(error.to_string()))?;
        let Json::Map(due) = state.get("due") else {
            return Err(broken("no due mapping".to_owned()));
        };
        if state.get("version").as_int() != Some(VERSION) {
            return Ok(State {
                older: true,
                ..State::default()
            });
        }
        let entries = due
            .iter()
            .filter_map(|(path, entry)| Some((path.to_owned(), Entry::read(entry)?)));
        Ok(State {
            mode: state.get("mode").as_str().map(str::to_owned),
            due: entries.collect(),
            older: false,
        })
    }

    /// Why every clock starts again, or None: the plan is an older cleanup's, or the cleanup now
    /// removes and the dates were set while it only reported, which is no notice of a removal.
    pub(super) fn restart_why(&self, mode: Mode) -> Option<String> {
        if self.older {
            return Some("the plan of an older cleanup".to_owned());
        }
        let was = self.mode.as_deref();
        let acted = was == Some(Mode::Enforce.to_string().as_str());
        (mode == Mode::Enforce && !self.due.is_empty() && !acted)
            .then(|| format!("the dates were set on {}", was.unwrap_or("None")))
    }
}

/// The state file's text.
pub(super) fn state_text(plan: &Plan, mode: Mode) -> String {
    let due: Map = plan
        .iter()
        .map(|(path, entry)| (path.as_str(), entry.json()))
        .collect();
    let state = object([
        ("version", VERSION.into()),
        ("mode", mode.to_string().into()),
        ("due", Json::Map(due)),
    ]);
    names::to_json(&dumps(&state, Style::default()))
}

/// Whether a path is one the walk did not finish, or below one.
fn unfinished(path: &str, found: &Found) -> bool {
    let mut path = path;
    loop {
        if found.unseen.contains(path) {
            return true;
        }
        let up = parent_of(path);
        if up == path {
            return false;
        }
        path = up;
    }
}

/// Every unit with its date, kept from the state for one listed before as it is now (its kind,
/// its files and its bytes: its owner was told of that); a new or changed one has none yet, and
/// with `restart` none has. What the walk did not reach stays as it was listed.
pub(super) fn plan(found: &Found, state: &State, now: f64, restart: bool) -> Plan {
    let nothing = Plan::new();
    let before = if restart { &nothing } else { &state.due };
    let mut plan = Plan::with_capacity(found.units.len());
    for (path, unit) in &found.units {
        let old = before.get(path).filter(|old| {
            (old.directory, old.files, old.bytes) == (unit.directory, unit.files, unit.bytes)
        });
        let mut marks = Vec::new();
        if let Some(old) = old {
            marks.extend(old.mark(Mark::Told).map(|at| (Mark::Told, at)));
            marks.extend(old.deferred().map(|at| (Mark::Deferred, at)));
        }
        let entry = Entry {
            user: unit.user.clone(),
            bytes: unit.bytes,
            files: unit.files,
            used: unit.used,
            identity: Some(unit.identity),
            directory: unit.directory,
            due: old.and_then(|old| old.due),
            dated: old.and_then(|old| old.dated),
            since: old.map_or(now, |old| old.since),
            marks,
        };
        plan.insert(path.clone(), entry);
    }
    for (path, old) in before {
        if !plan.contains_key(path) && unfinished(path, found) {
            plan.insert(path.clone(), old.clone());
        }
    }
    plan
}

/// The bytes in use and in all of the file system, what is not free to an ordinary writer
/// counted as used, as df does.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Space {
    pub(super) used: f64,
    pub(super) total: f64,
}

fn space(root: &str) -> Result<Space, Error> {
    let st = statvfs(names::os(root).as_os_str()).map_err(|error| Error::at(root, error))?;
    let bytes = |blocks: u64| {
        let bytes = blocks.saturating_mul(st.fragment_size());
        float(i64::try_from(bytes).unwrap_or(i64::MAX))
    };
    let used = st.blocks().saturating_sub(st.blocks_available());
    Ok(Space {
        used: bytes(used),
        total: bytes(st.blocks()),
    })
}

/// Gives a unit its date: the grace period ahead, of one deferred before no earlier than its
/// deferral said.
fn date(entry: &mut Entry, config: &Config, now: f64) {
    let ahead = now + float(config.grace_days) * DAY;
    let deferred = entry
        .deferred()
        .map(|at| at + float(config.stale_days) * DAY);
    entry.dated = Some(now);
    entry.due = Some(deferred.map_or(ahead, |until| ahead.max(until)));
}

/// Gives and takes removal dates, and tells how full the file system is, None without a fill
/// level. Without one every unit without a date gets it. With one: at it or under every date is
/// taken back; over it, the units unused longest get one until those dated bring the fill down.
/// When the fill cannot be read no date changes.
pub(super) fn schedule(config: &Config, plan: &mut Plan, now: f64) -> Result<Option<Space>, Error> {
    let Some(fill) = config.fill else {
        for entry in plan.values_mut().filter(|entry| entry.due.is_none()) {
            date(entry, config, now);
        }
        return Ok(None);
    };
    let space = space(&config.root)?;
    if space.total <= 0.0 {
        let error = std::io::Error::other("it reports no size");
        return Err(Error::unnamed(error));
    }
    say(&format!(
        "{} is {:.1}% full; over {}% the units unused longest get a removal date, down to {}%",
        config.root,
        100.0 * space.used / space.total,
        general(100.0 * fill.above, 6),
        general(100.0 * fill.down_to, 6)
    ))?;
    if space.used <= fill.above * space.total {
        let mut taken = 0_usize;
        for entry in plan.values_mut().filter(|entry| entry.due.is_some()) {
            (entry.due, entry.dated) = (None, None);
            taken += 1;
        }
        if taken > 0 {
            say(&format!(
                "{taken} removal dates taken back: there is room again"
            ))?;
        }
        return Ok(Some(space));
    }
    // What goes by then counts; one deferred past it does not.
    let soon = now + float(config.grace_days) * DAY;
    let going = plan
        .values()
        .filter(|entry| entry.due.is_some_and(|due| due <= soon))
        .map(|entry| entry.bytes);
    let mut left = space.used - float(total(going));
    let mut undated: Vec<(f64, &String, &mut Entry)> = plan
        .iter_mut()
        .filter(|(_, entry)| entry.due.is_none())
        .map(|(path, entry)| (entry.used, path, entry))
        .collect();
    undated.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.cmp(b.1)));
    for (_, _, entry) in undated {
        if left <= fill.down_to * space.total {
            break;
        }
        date(entry, config, now);
        left -= float(entry.bytes);
    }
    Ok(Some(space))
}
