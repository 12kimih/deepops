//! Who is a person on this host: an account from `UID_MIN` to `UID_MAX` of /etc/login.defs that
//! is none of deepops' service accounts, whose numbers may lie in that range.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Component, Path, PathBuf};

use ct_sys::accounts;
use ct_text::text::{all_digits, words};
use ct_text::{Json, number};
use nix::unistd::User;

use crate::Site;

const LOGIN_DEFS: &str = "/etc/login.defs";
/// Where homes are, with no local account to show it.
const HOME_ROOT: &str = "/home";

/// The numbers a person's account may have.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct People {
    first: i64,
    last: i64,
    services: BTreeSet<i64>,
}

fn login_defs(text: &str, name: &str, default: i64) -> i64 {
    let value = |line: &str| match words(line).as_slice() {
        [key, value, ..] if *key == name && all_digits(value) => number::parse_int(value),
        _ => None,
    };
    text.lines().find_map(value).unwrap_or(default)
}

impl People {
    /// By this host's login.defs and the site facts' service accounts.
    pub fn of_host(site: &Site) -> Self {
        // A host without the file has the defaults, as the system's own tools do.
        let text = fs::read_to_string(LOGIN_DEFS).unwrap_or_default();
        People::new(&text, site)
    }

    pub fn new(login_defs_text: &str, site: &Site) -> Self {
        let listed = site.get("service_uids").items().iter();
        let services = listed.filter_map(|uid| match uid {
            Json::Int(n) => Some(*n),
            Json::Str(text) if all_digits(text) => number::parse_int(text),
            _ => None,
        });
        People {
            first: login_defs(login_defs_text, "UID_MIN", 1000),
            last: login_defs(login_defs_text, "UID_MAX", 60000),
            services: services.collect(),
        }
    }

    /// The people of a config that names their first and last number.
    pub fn between(first: i64, last: i64, site: &Site) -> Self {
        People {
            first,
            last,
            ..People::new("", site)
        }
    }

    /// Whether the number lies where people's do, a service's there too.
    pub fn spans(&self, uid: i64) -> bool {
        (self.first..=self.last).contains(&uid)
    }

    /// Whether the number is root's, a system account's or a service's of deepops.
    pub fn is_service(&self, uid: i64) -> bool {
        uid < self.first || self.services.contains(&uid)
    }

    pub fn is_person(&self, uid: i64) -> bool {
        self.spans(uid) && !self.services.contains(&uid)
    }

    /// The account whose home directory a path is, asked for by the path's last part: nothing
    /// is read at the path, which may be on a server that does not answer.
    pub fn home_owner(&self, path: &Path) -> Option<User> {
        let path = normal(path);
        let entry = accounts::by_name(path.file_name()?.to_str()?)?;
        let same = entry.dir.is_absolute() && normal(&entry.dir) == path;
        (same && self.is_person(entry.uid.as_raw().into())).then_some(entry)
    }

    /// The people this host knows, by login: its own accounts, and those of the directory with
    /// a home beside one of them or in /home. A directory lists nobody when asked for all.
    pub fn all(&self) -> Vec<User> {
        let local = fs::read_to_string("/etc/passwd").unwrap_or_default();
        let named = local
            .lines()
            .filter_map(|line| line.split(':').next())
            .filter_map(accounts::by_name);
        let mut found: BTreeMap<String, User> = named
            .filter(|user| self.is_person(user.uid.as_raw().into()))
            .map(|user| (user.name.clone(), user))
            .collect();
        let homes = found.values().filter(|user| user.dir.is_absolute());
        let mut parents: BTreeSet<PathBuf> = homes
            .filter_map(|user| normal(&user.dir).parent().map(Path::to_owned))
            .collect();
        parents.insert(PathBuf::from(HOME_ROOT));
        parents.remove(Path::new("/"));
        for parent in parents {
            // A parent that is not here, or not readable, shows nobody.
            let Ok(entries) = fs::read_dir(&parent) else {
                continue;
            };
            for entry in entries.filter_map(Result::ok) {
                let name = entry.file_name();
                if name.to_str().is_some_and(|name| found.contains_key(name)) {
                    continue;
                }
                if let Some(user) = self.home_owner(&parent.join(name)) {
                    found.insert(user.name.clone(), user);
                }
            }
        }
        found.into_values().collect()
    }
}

/// `os.path.normpath`: without `.`, `..` and doubled slashes, nothing looked at.
fn normal(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other),
        }
    }
    out
}
