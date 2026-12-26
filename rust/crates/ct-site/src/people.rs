//! Who is a person on this host: an account from `UID_MIN` to `UID_MAX` of /etc/login.defs that
//! is none of deepops' service accounts, whose numbers may lie in that range.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Component, Path, PathBuf};

use ct_sys::accounts;
use ct_sys::exits::Failure;
use ct_sys::shares;
use ct_text::text::{all_digits, words};
use ct_text::{Json, number};
use nix::unistd::User;

use crate::config::{self, Error};
use crate::facts;

const LOGIN_DEFS: &str = "/etc/login.defs";
/// Where homes are, with no local account to show it.
const HOME_ROOT: &str = "/home";

/// deepops' service accounts, whose numbers may lie where people's do.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Services {
    Listed(BTreeSet<i64>),
    /// Which they are is not known: nobody is taken for a person, so nothing is ended, moved,
    /// told or counted as a person's.
    Unknown,
}

impl Services {
    /// Those of the site facts of this host. A file that is missing, damaged or without them is no
    /// answer, never "none".
    pub fn of_host() -> Result<Self, Error> {
        Services::read(&facts::path())
    }

    /// Those of the facts in another file.
    pub fn read(path: &str) -> Result<Self, Error> {
        let wrong = |what: &str| Error::Wrong {
            path: path.to_owned(),
            what: what.to_owned(),
        };
        let facts = config::read(path)?;
        let listed = facts.get("service_uids").ok_or_else(|| {
            wrong("service_uids is missing; rerun playbooks/slurm-cluster/cluster-tools.yml")
        })?;
        Services::of(listed).ok_or_else(|| wrong("service_uids is not a list of numbers"))
    }

    /// Those of a list of numbers; None for anything else.
    pub fn of(listed: &Json) -> Option<Self> {
        let Json::List(listed) = listed else {
            return None;
        };
        let number = |uid: &Json| match uid {
            Json::Int(n) => Some(*n).filter(|n| *n >= 0),
            Json::Str(text) if all_digits(text) => number::parse_int(text),
            _ => None,
        };
        listed
            .iter()
            .map(number)
            .collect::<Option<_>>()
            .map(Services::Listed)
    }

    fn has(&self, uid: i64) -> bool {
        match self {
            Services::Listed(uids) => uids.contains(&uid),
            Services::Unknown => true,
        }
    }
}

/// The numbers a person's account may have.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct People {
    first: i64,
    last: i64,
    services: Services,
}

fn login_defs(text: &str, name: &str, default: i64) -> i64 {
    let value = |line: &str| match words(line).as_slice() {
        [key, value, ..] if *key == name && all_digits(value) => number::parse_int(value),
        _ => None,
    };
    text.lines().find_map(value).unwrap_or(default)
}

/// This host's login.defs. A host without the file has the defaults, as the system's own tools do.
fn own_login_defs() -> String {
    fs::read_to_string(LOGIN_DEFS).unwrap_or_default()
}

/// Whether a number is root's, a system account's or a service's of deepops on this host. The
/// facts are asked only for a number where people's lie.
pub fn is_service_here(uid: i64) -> Result<bool, Error> {
    let first = login_defs(&own_login_defs(), "UID_MIN", 1000);
    Ok(uid < first || Services::of_host()?.has(uid))
}

impl People {
    /// By this host's login.defs and the site facts' service accounts.
    pub fn of_host() -> Result<Self, Error> {
        Ok(People::new(&own_login_defs(), Services::of_host()?))
    }

    pub fn new(login_defs_text: &str, services: Services) -> Self {
        People {
            first: login_defs(login_defs_text, "UID_MIN", 1000),
            last: login_defs(login_defs_text, "UID_MAX", 60000),
            services,
        }
    }

    /// The people of a config that names their first and last number.
    pub fn between(first: i64, last: i64, services: Services) -> Self {
        People {
            first,
            last,
            services,
        }
    }

    /// Whether the number lies where people's do, a service's there too.
    pub fn spans(&self, uid: i64) -> bool {
        (self.first..=self.last).contains(&uid)
    }

    /// Whether the number is root's, a system account's or a service's of deepops.
    pub fn is_service(&self, uid: i64) -> bool {
        uid < self.first || self.services.has(uid)
    }

    pub fn is_person(&self, uid: i64) -> bool {
        self.spans(uid) && !self.services.has(uid)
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
    /// a home beside one of them or in /home. A directory lists nobody when asked for all. Where
    /// homes are on a share that gives no answer nobody is known to be missing, so that is a
    /// failure and no shorter list.
    pub fn all(&self) -> Result<Vec<User>, Failure> {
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
        shares::require(&parents)?;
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
        Ok(found.into_values().collect())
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn facts_that_do_not_say_are_no_answer() {
        for (listed, known) in [
            ("[]", true),
            ("[472, \"22078\"]", true),
            ("472", false),
            ("[\"x\"]", false),
            ("[3.5]", false),
            ("[-1]", false),
            ("null", false),
        ] {
            let listed = ct_text::json::parse(listed).unwrap();
            assert_eq!(Services::of(&listed).is_some(), known, "{listed:?}");
        }
        let error = Services::read("/nonexistent/cluster.json").unwrap_err();
        assert!(error.to_string().contains("cannot be read"), "{error}");
    }

    #[test]
    fn nobody_is_a_person_while_the_services_are_not_known() {
        let people = People::between(1000, 60000, Services::Unknown);
        assert!(people.spans(2001) && people.is_service(2001) && !people.is_person(2001));
    }
}
