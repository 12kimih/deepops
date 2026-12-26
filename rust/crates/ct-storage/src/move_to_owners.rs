//! move-to-owners: each top-level entry of a directory everyone wrote into, moved into its
//! owner's home (playbooks/utilities/move-to-owners.yml, and a maintenance window's work).
//!
//! Within one filesystem a move is a rename, at once whatever the size. An entry whose owner is
//! nobody the config names stays, as does one whose destination exists or whose owner's home or
//! subdirectory is not a directory of their own: the move runs as root in a place its owner
//! writes in, and goes nowhere that owner could point it.

use std::collections::BTreeMap;
use std::ffi::{OsStr, OsString};
use std::io;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::run_main;
use ct_site::config::{self, Keys, Kind};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{accounts, output};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::text::{all_digits, repr};

use crate::handles::{self, Directory};
use crate::{logins, names};

const USAGE: &str = "    move-to-owners plan CONFIG     the moves as JSON; nothing is moved
    move-to-owners apply CONFIG    make them; the JSON says what moved";

/// The keys of the config, which a maintenance window's work has too.
pub const KEYS: Keys<'static> = Keys {
    needed: &[
        ("source", Kind::Text),
        ("home_root", Kind::Text),
        ("subdir", Kind::Text),
        ("logins", Kind::Map),
        ("home_mode", Kind::Text),
    ],
    optional: &[("remove_source", Kind::Flag)],
    retired: &[],
};

/// What to move, and where.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Config {
    source: PathBuf,
    home_root: PathBuf,
    /// A plain name: an entry goes to `<home_root>/<login>/<subdir>/<its name>`.
    subdir: OsString,
    /// The mode of that directory.
    home_mode: u32,
    /// The login of each active person, by their UID.
    logins: BTreeMap<String, String>,
    /// Whether the source goes once it is empty.
    remove_source: bool,
}

/// An entry and where it goes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Move {
    pub path: PathBuf,
    pub uid: u32,
    pub login: String,
    pub to: PathBuf,
    name: OsString,
}

/// What a source holds: what moves, what stays as nobody's named, what cannot move.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Plan {
    pub moves: Vec<Move>,
    pub kept: Vec<PathBuf>,
    pub blocked: Vec<PathBuf>,
}

/// What the moves came to.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Done {
    pub moved: Vec<Move>,
    pub kept: Vec<PathBuf>,
    pub blocked: Vec<PathBuf>,
    /// The source, where it was emptied and removed.
    pub removed: Option<PathBuf>,
}

/// An absolute path that ends in no slash, on one line but for its last character.
fn is_source(path: &str) -> bool {
    let mut characters = path.chars();
    let (first, last) = (characters.next(), characters.next_back());
    first == Some('/') && last.is_some_and(|c| c != '/') && !characters.any(|c| c == '\n')
}

fn is_plain_name(name: &str) -> bool {
    name.starts_with(|c: char| c.is_ascii_alphanumeric())
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
}

/// The number of a mode written as `0750`.
fn mode_of(text: &str) -> Option<u32> {
    let digits = text.strip_prefix('0').filter(|digits| digits.len() == 3)?;
    if digits.bytes().all(|digit| (b'0'..=b'7').contains(&digit)) {
        u32::from_str_radix(digits, 8).ok()
    } else {
        None
    }
}

impl Config {
    /// The config of a map its keys were checked in, or a refusal that names `place` and what it
    /// cannot be moved with.
    pub fn new(map: &Map, place: &str) -> Result<Self, Failure> {
        let refused = |what: String| Err(Failure::CannotRun(format!("{place}: {what}")));
        let text = |key: &str| map.get(key).map_or("", Json::text);
        let (source, subdir, mode) = (text("source"), text("subdir"), text("home_mode"));
        if !is_source(source) {
            return refused(format!(
                "source is an absolute directory, not {}",
                repr(source)
            ));
        }
        if !is_plain_name(subdir) {
            return refused(format!("subdir is a plain name, not {}", repr(subdir)));
        }
        let Some(home_mode) = mode_of(mode) else {
            return refused(format!(
                "home_mode is a mode such as 0750, not {}",
                repr(mode)
            ));
        };
        let mut logins = BTreeMap::new();
        for (uid, login) in map
            .get("logins")
            .and_then(Json::as_map)
            .into_iter()
            .flatten()
        {
            match login
                .as_str()
                .filter(|login| all_digits(uid) && logins::valid(login))
            {
                Some(login) => logins.insert(uid.to_owned(), login.to_owned()),
                None => {
                    return refused(format!(
                        "logins maps a UID to a login, not {}: {}",
                        repr(uid),
                        login.repr()
                    ));
                }
            };
        }
        Ok(Config {
            source: source.into(),
            home_root: text("home_root").into(),
            subdir: subdir.into(),
            home_mode,
            logins,
            remove_source: map.get("remove_source").is_some_and(Json::truthy),
        })
    }

    fn load(path: &str) -> Result<Self, Failure> {
        Config::new(&config::require(path, KEYS)?, path)
    }

    /// The source open, and what is to become of each entry in it, by name; None where it is gone.
    fn survey(&self) -> Result<Option<(Directory, Plan)>, Failure> {
        let Some(look) = handles::look(&self.source).unwrap_or_default() else {
            return Ok(None);
        };
        let source = &self.source;
        if !look.is_directory() {
            return Err(Failure::CannotRun(format!(
                "{} is not a directory",
                source.display()
            )));
        }
        let failed = |error| Failure::file(source, error);
        let homes = std::fs::metadata(&self.home_root)
            .map_err(|error| Failure::file(&self.home_root, error))?;
        if look.identity.device != std::os::unix::fs::MetadataExt::dev(&homes) {
            return Err(Failure::CannotRun(format!(
                "{} is on another filesystem than {}: a move there is a rename, across filesystems it would copy",
                source.display(),
                self.home_root.display()
            )));
        }
        let open = Directory::open(source).map_err(failed)?;
        let found = open.sorted_names().map_err(failed)?;
        let mut plan = Plan::default();
        for name in found {
            let path = source.join(&name);
            let uid = match open.look(&name) {
                Ok(Some(look)) => look.owner(),
                // Gone since the listing.
                Ok(None) => continue,
                // A dead mount: whose it is cannot be read.
                Err(_) => {
                    plan.blocked.push(path);
                    continue;
                }
            };
            let Some(login) = self.logins.get(&uid.to_string()) else {
                plan.kept.push(path);
                continue;
            };
            let home = self.home_root.join(login);
            let below = home.join(&self.subdir);
            let to = below.join(&name);
            if is_open(uid, &home, &below, &to).map_err(|error| Failure::file(&below, error))? {
                let login = login.clone();
                plan.moves.push(Move {
                    path,
                    uid,
                    login,
                    to,
                    name,
                });
            } else {
                plan.blocked.push(path);
            }
        }
        Ok(Some((open, plan)))
    }

    /// What would move now; nothing is changed. A source already gone is nothing to move, one
    /// on another filesystem than the homes is refused: a move there would copy.
    pub fn plan(&self) -> Result<Plan, Failure> {
        Ok(self.survey()?.map(|(_, plan)| plan).unwrap_or_default())
    }

    /// Makes the moves. One whose place changed since it was planned, or that cannot be renamed
    /// (a mount point), is blocked instead; one gone meanwhile is nothing to move; the rest go
    /// on either way.
    pub fn apply(&self) -> Result<Done, Failure> {
        let mut done = Done::default();
        if let Some((source, plan)) = self.survey()? {
            (done.kept, done.blocked) = (plan.kept, plan.blocked);
            for each in plan.moves {
                // What stopped it is told by the entry still being there.
                if self.carry(&source, &each).unwrap_or(false) {
                    done.moved.push(each);
                } else if source.look(&each.name).is_ok_and(|look| look.is_some()) {
                    done.blocked.push(each.path);
                }
            }
        }
        // An entry that stayed, or came, keeps the source: it is not removed.
        if self.remove_source && std::fs::remove_dir(&self.source).is_ok() {
            done.removed = Some(self.source.clone());
        }
        done.blocked
            .sort_by_cached_key(|path| handles::order(path.as_os_str()));
        Ok(done)
    }

    /// Renames one entry into its owner's subdirectory; whether it moved. Each step is by a
    /// directory opened as itself and seen to be the owner's.
    fn carry(&self, source: &Directory, each: &Move) -> io::Result<bool> {
        let home = Directory::open(&self.home_root.join(&each.login))?;
        if home.own()?.owner() != each.uid {
            return Ok(false);
        }
        let made = home.make(&self.subdir, self.home_mode)?;
        let below = home.below(&self.subdir)?;
        if made {
            // The home is its owner's, who may have put another's directory in its place.
            if !below.is_empty()? {
                return Ok(false);
            }
            let group = accounts::by_uid(each.uid).map(|user| user.gid.as_raw());
            below.give(each.uid, group, self.home_mode)?;
        } else if below.own()?.owner() != each.uid {
            return Ok(false);
        }
        let name: &OsStr = &each.name;
        let seen = source.hold(name)?;
        if seen.look.owner() != each.uid || below.look(name)?.is_some() {
            // Another's, or the destination has the name, by now.
            return Ok(false);
        }
        source.rename_seen(name, &below, name, &seen)
    }
}

/// Whether nothing stands in the way of an entry on its way to its owner.
fn is_open(uid: u32, home: &Path, below: &Path, to: &Path) -> io::Result<bool> {
    Ok(handles::owned_by(home, uid)? == Some(true)
        && handles::owned_by(below, uid)? != Some(false)
        // One that cannot be looked at is no entry in the way: the rename says so.
        && !handles::look(to).is_ok_and(|look| look.is_some()))
}

fn paths(list: &[PathBuf]) -> Json {
    Json::List(
        list.iter()
            .map(|path| names::text(path.as_os_str()).into())
            .collect(),
    )
}

fn moves(list: &[Move]) -> Json {
    let one = |each: &Move| {
        object([
            ("path", names::text(each.path.as_os_str()).into()),
            ("uid", i64::from(each.uid).into()),
            ("login", each.login.as_str().into()),
            ("to", names::text(each.to.as_os_str()).into()),
        ])
    };
    Json::List(list.iter().map(one).collect())
}

impl Plan {
    pub fn to_json(&self) -> Json {
        object([
            ("move", moves(&self.moves)),
            ("kept", paths(&self.kept)),
            ("blocked", paths(&self.blocked)),
        ])
    }
}

impl Done {
    pub fn to_json(&self) -> Json {
        let removed = self
            .removed
            .as_ref()
            .map(|path| names::text(path.as_os_str()))
            .unwrap_or_default();
        object([
            ("moved", moves(&self.moved)),
            ("kept", paths(&self.kept)),
            ("blocked", paths(&self.blocked)),
            ("removed", removed.into()),
        ])
    }
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(words: Vec<String>) -> ExitCode {
    let act = match words.as_slice() {
        [action, path] if action == "plan" => (false, path.clone()),
        [action, path] if action == "apply" => (true, path.clone()),
        _ => {
            output::say(USAGE);
            return ExitCode::from(CANNOT_RUN);
        }
    };
    run_main("move-to-owners", move || {
        let (moving, path) = act;
        let config = Config::load(&path)?;
        let said = if moving {
            config.apply()?.to_json()
        } else {
            config.plan()?.to_json()
        };
        let style = Style {
            indent: Some(1),
            sort_keys: true,
            ..Style::default()
        };
        output::write(&(names::to_json(&dumps(&said, style)) + "\n"))?;
        Ok(OK)
    })
}
