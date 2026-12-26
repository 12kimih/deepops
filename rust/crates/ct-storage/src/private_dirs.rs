//! Each login's own /tmp and /var/tmp, turned on at a moment nobody is logged in, and the way
//! back for a login that keeps the shared ones (`roles/login_private_dirs`, and a maintenance
//! window's work).
//!
//! `pam_namespace` is in the session stack from the deploy on and does nothing while no
//! directory is named in its settings, so the switch writes one settings file and a mistake
//! here cannot refuse a login. The move keeps every path a person uses: /var/tmp/work, theirs,
//! becomes /var/tmp-inst/LOGIN/work, which their next login shows as /var/tmp/work again.

mod carry;
mod way_back;

use std::ffi::OsStr;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::run_main;
use ct_site::config::{Keys, Kind, require};
use ct_site::people::People;
use ct_sys::exits::{CANNOT_RUN, Failure, OK, reason};
use ct_sys::{accounts, files, output};
use ct_text::Json;
use ct_text::json::{Style, dumps, object};
use ct_text::text;

use crate::handles::{self, Directory, Entry, Look};
use crate::names;

pub use way_back::{GivenBack, give_back};

const USAGE: &str = "usage: login-private-dirs plan|apply CONFIG";
const KEYS: Keys<'static> = Keys {
    needed: &[("paths", Kind::List), ("logins", Kind::List)],
    optional: &[],
    retired: &[],
};
const INSTANCE_SUFFIX: &str = "-inst";
/// Why an entry stays that another took the name of between the look and the move: it is put
/// back, never moved into the wrong person's instance.
const CHANGED: &str = "it changed hands while it was moved";
/// The interactive session stack a login passes (Debian's pam-auth-update writes it).
pub const SESSION_STACK: &str = "/etc/pam.d/common-session";
/// The shells of an account nobody logs in with: it never gets an instance of its own.
const NO_LOGIN: [&str; 4] = [
    "/usr/sbin/nologin",
    "/sbin/nologin",
    "/bin/false",
    "/usr/bin/false",
];

/// What the directory of the instances must be.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Parent {
    pub owner: u32,
    pub mode: u32,
}

/// As `pam_namespace` requires it.
pub const PARENT: Parent = Parent { owner: 0, mode: 0 };

/// Moves an entry held open into another directory under a name: renamed, or carried over where
/// a rename cannot reach; whether it was the one held that moved.
fn moved(
    source: &Directory,
    name: &OsStr,
    target: &Directory,
    to: &OsStr,
    seen: &Entry,
) -> io::Result<bool> {
    match source.rename_seen(name, target, to, seen) {
        Err(error) if error.kind() == io::ErrorKind::CrossesDevices => {
            carry::carry(source, name, target, to, seen)
        }
        moved => moved,
    }
}

/// What the moves came to.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Moved {
    /// From where, to where.
    pub moved: Vec<(PathBuf, PathBuf)>,
    /// Entries that stay: the instance has the name, or what should hold it is not right.
    pub blocked: Vec<PathBuf>,
    /// Entries that stay, each with why.
    pub failed: Vec<(PathBuf, String)>,
}

fn without_slash(path: &str) -> &str {
    path.trim_end_matches('/')
}

/// Where the instances of a directory live.
pub fn instance_parent(path: &str) -> String {
    format!("{}{INSTANCE_SUFFIX}", without_slash(path))
}

/// A login's instance of a directory (namespace.conf's method user).
pub fn instance(path: &str, login: &str) -> PathBuf {
    Path::new(&instance_parent(path)).join(login)
}

/// Whether a login passes `pam_namespace`: without it the settings change nothing.
pub fn in_login_stack(stack: &Path) -> bool {
    // A stack that is not here has it not.
    let text = fs::read(stack).unwrap_or_default();
    let text = String::from_utf8_lossy(&text);
    let named = |line: &str| {
        let said = line.split('#').next().unwrap_or_default();
        said.contains("pam_namespace.so")
    };
    text.lines().any(named)
}

/// Whether the settings that give each login its own directories are written.
pub fn active(settings: &Path) -> bool {
    settings.is_file()
}

/// Writes the settings; whether anything changed.
pub fn activate(settings: &Path, wanted: &str) -> Result<bool, Failure> {
    match fs::read(settings) {
        Ok(there) => {
            if text::of_file(there).is_ok_and(|there| there == wanted) {
                return Ok(false);
            }
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(Failure::file(settings, error)),
    }
    files::write_atomic(settings, wanted, 0o644)?;
    Ok(true)
}

/// Takes the settings back: the next login gets the shared directories again.
pub fn deactivate(settings: &Path) -> Result<(), Failure> {
    match fs::remove_file(settings) {
        Err(error) if error.kind() != io::ErrorKind::NotFound => {
            Err(Failure::file(settings, error))
        }
        _ => Ok(()),
    }
}

/// Refuses a directory whose instances have no parent `pam_namespace` takes.
pub fn check_parents(paths: &[String], wanted: Parent) -> Result<(), Failure> {
    let looked = |path: &str| {
        let missing = || io::Error::from(nix::errno::Errno::ENOENT);
        let look = handles::look(Path::new(path)).and_then(|look| look.ok_or_else(missing));
        look.map_err(|error| Failure::CannotRun(format!("{path}: {}", reason(&error))))
    };
    for path in paths {
        let parent = instance_parent(path);
        looked(path)?;
        let have = looked(&parent)?;
        if !have.is_directory() || (have.owner(), have.permissions()) != (wanted.owner, wanted.mode)
        {
            return Err(Failure::CannotRun(format!(
                "{parent} must be a directory of root's with mode 0000 (pam_namespace refuses another)"
            )));
        }
    }
    Ok(())
}

/// `os.path.dirname`.
fn above(path: &str) -> &str {
    let head = path.rsplit_once('/').map_or("", |(head, _)| head);
    let short = without_slash(head);
    match (path.starts_with('/'), short) {
        (true, "") => "/",
        _ => short,
    }
}

/// Refuses a directory of one entry a person that is not directly in one of the shared ones.
pub fn check_nested(paths: &[String], nested: &[String]) -> Result<(), Failure> {
    for holder in nested {
        let up = above(without_slash(holder));
        if !holder.starts_with('/') || !paths.iter().any(|path| without_slash(path) == up) {
            return Err(Failure::CannotRun(format!(
                "{holder} is not a directory directly in one of {}",
                paths.join(", ")
            )));
        }
    }
    Ok(())
}

/// Makes a directory of a name with the owner and mode of another, and opens it.
fn made_like(place: &Directory, name: &OsStr, like: &Look) -> io::Result<()> {
    if !place.make(name, 0o700)? {
        return Err(nix::errno::Errno::EEXIST.into());
    }
    place
        .below(name)?
        .give(like.owner(), Some(like.gid), like.permissions())
}

/// Moves one entry, held open while it is judged; why it could not move. What is found gone is
/// nothing to move; after any other error the entry stays where it is and the next one goes on.
fn each(
    source: &Directory,
    name: &OsStr,
    carry: impl FnOnce(&Entry) -> io::Result<()>,
) -> Option<String> {
    let error = source.hold(name).and_then(|seen| carry(&seen)).err()?;
    let again = source.hold(name).err();
    let gone = again.is_some_and(|error| error.kind() == io::ErrorKind::NotFound);
    (!gone).then(|| reason(&error))
}

/// One shared directory on its way into its people's instances.
struct Shared<'a> {
    path: &'a str,
    /// What it is itself: each instance is made like it.
    look: Look,
    open: Directory,
    instances: Directory,
    excluded: &'a [String],
    people: &'a People,
}

impl Shared<'_> {
    /// The login whose instance takes an entry of the account; None when it stays: the
    /// system's, a service's, one without a login shell (its processes keep the shared
    /// directory), one excluded, a number no account has.
    fn login(&self, uid: u32) -> Option<String> {
        if !self.people.is_person(uid.into()) {
            return None;
        }
        let account = accounts::by_uid(uid)?;
        let stays = NO_LOGIN
            .iter()
            .any(|shell| account.shell == Path::new(shell))
            || self.excluded.contains(&account.name);
        (!stays).then_some(account.name)
    }

    /// The shared directory opened as itself.
    fn own(&self) -> io::Result<Directory> {
        Directory::open(Path::new(self.path))
    }

    /// The login's instance, made as `pam_namespace` makes it when missing.
    fn instance(&self, login: &str) -> io::Result<Directory> {
        let name = OsStr::new(login);
        if !self.instances.has_directory(name) {
            made_like(&self.instances, name, &self.look)?;
        }
        self.instances.enter(name)
    }

    fn carry(&self, name: &OsStr, entry: &Path, seen: &Entry, out: &mut Moved) -> io::Result<()> {
        let Some(login) = self.login(seen.look.owner()) else {
            return Ok(());
        };
        let theirs = self.instance(&login)?;
        // One that cannot be looked at is no entry in the way: the rename says so.
        if theirs.look(name).is_ok_and(|look| look.is_some()) {
            out.blocked.push(entry.to_owned());
            return Ok(());
        }
        // As itself: nothing goes where a link in its place leads.
        let (shared, theirs) = (self.own()?, self.instances.below(OsStr::new(&login))?);
        if moved(&shared, name, &theirs, name, seen)? {
            let to = instance(self.path, &login).join(name);
            out.moved.push((entry.to_owned(), to));
        } else {
            out.failed.push((entry.to_owned(), CHANGED.to_owned()));
        }
        Ok(())
    }

    /// Each entry of a directory that holds one a person, into the same name in its owner's
    /// instance. Such a directory is the system's, made so that nobody takes another's name
    /// first, and is never moved whole.
    fn carry_nested(&self, holder: &str, out: &mut Moved) -> Result<(), Failure> {
        let place = Path::new(holder);
        let failed = |error| Failure::file(place, error);
        let base = place.file_name().unwrap_or_default();
        let Some(made) = self.open.look(base).map_err(failed)? else {
            return Ok(());
        };
        if !made.is_directory() {
            out.blocked.push(place.to_owned());
            return Ok(());
        }
        let source = self.open.below(base).map_err(failed)?;
        for name in source.sorted_names().map_err(failed)? {
            let entry = place.join(&name);
            let why = each(&source, &name, |seen| {
                let Some(login) = self.login(seen.look.owner()) else {
                    return Ok(());
                };
                let theirs = self.instance(&login)?;
                if !theirs.look(base).is_ok_and(|look| look.is_some()) {
                    made_like(&theirs, base, &made)?;
                }
                // A link, no directory or another's: not where it was meant to go.
                let owned =
                    |there: &Directory| there.own().is_ok_and(|own| own.owner() == made.owner());
                let Some(there) = theirs.below(base).ok().filter(owned) else {
                    out.blocked.push(entry.clone());
                    return Ok(());
                };
                if there.look(&name)?.is_some() {
                    out.blocked.push(entry.clone());
                } else if moved(&source, &name, &there, &name, seen)? {
                    let to = instance(self.path, &login).join(base).join(&name);
                    out.moved.push((entry.clone(), to));
                } else {
                    out.failed.push((entry.clone(), CHANGED.to_owned()));
                }
                Ok(())
            });
            out.failed.extend(why.map(|why| (entry, why)));
        }
        Ok(())
    }
}

/// Moves each person's own top-level entries of the shared directories into their instance, and
/// their entries of each directory of `nested`. Refuses before any move where the instances
/// have no right parent.
pub fn migrate(
    paths: &[String],
    excluded: &[String],
    nested: &[String],
    people: &People,
    parent: Parent,
) -> Result<Moved, Failure> {
    check_parents(paths, parent)?;
    check_nested(paths, nested)?;
    let mut holders: Vec<&str> = nested.iter().map(|holder| without_slash(holder)).collect();
    holders.sort_unstable();
    holders.dedup();
    let mut out = Moved::default();
    for path in paths {
        let place = Path::new(path);
        let failed = |error| Failure::file(place, error);
        let instances = instance_parent(path);
        let shared = Shared {
            path,
            look: handles::look(place)
                .and_then(|look| look.ok_or_else(|| io::ErrorKind::NotFound.into()))
                .map_err(failed)?,
            open: Directory::reach(place).map_err(failed)?,
            instances: Directory::open(Path::new(&instances))
                .map_err(|error| Failure::file(&instances, error))?,
            excluded,
            people,
        };
        for name in shared.open.sorted_names().map_err(failed)? {
            let entry = place.join(&name);
            // Never moved whole: its entries are, below.
            if holders.iter().any(|holder| entry.as_os_str() == *holder) {
                continue;
            }
            let why = each(&shared.open, &name, |seen| {
                shared.carry(&name, &entry, seen, &mut out)
            });
            out.failed.extend(why.map(|why| (entry, why)));
        }
        for holder in &holders {
            if above(holder) == without_slash(path) {
                shared.carry_nested(holder, &mut out)?;
            }
        }
    }
    Ok(out)
}

fn pairs(list: &[(PathBuf, PathBuf)]) -> Json {
    let one = |(from, to): &(PathBuf, PathBuf)| {
        Json::from(vec![
            names::text(from.as_os_str()),
            names::text(to.as_os_str()),
        ])
    };
    Json::List(list.iter().map(one).collect())
}

fn reasons(list: &[(PathBuf, String)]) -> Json {
    let one = |(what, why): &(PathBuf, String)| {
        Json::from(vec![names::text(what.as_os_str()), why.clone()])
    };
    Json::List(list.iter().map(one).collect())
}

/// How the lists are printed.
const PRINTED: Style = Style {
    indent: Some(1),
    unicode: false,
    sort_keys: true,
};

impl Moved {
    /// The lists as JSON.
    pub fn written(&self) -> String {
        let blocked = self
            .blocked
            .iter()
            .map(|path| names::text(path.as_os_str()).into());
        let lists = object([
            ("moved", pairs(&self.moved)),
            ("blocked", Json::List(blocked.collect())),
            ("failed", reasons(&self.failed)),
        ]);
        names::to_json(&dumps(&lists, PRINTED))
    }
}

/// The logins that have an instance to give back.
fn plan(paths: &[String], logins: &[String]) -> Json {
    let has = |login: &&String| paths.iter().any(|path| instance(path, login).is_dir());
    let having: Vec<&str> = logins.iter().filter(has).map(String::as_str).collect();
    object([("logins", having.into())])
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let (applying, path) = match arguments.as_slice() {
        [action, path] if action == "plan" => (false, path),
        [action, path] if action == "apply" => (true, path),
        _ => {
            output::say(USAGE);
            return ExitCode::from(CANNOT_RUN);
        }
    };
    run_main("login-private-dirs", || {
        let config = require(path, KEYS)?;
        let list = |key: &str| -> Vec<String> {
            let items = config.get(key).map_or(&[][..], Json::items);
            items
                .iter()
                .filter_map(|item| item.as_str().map(str::to_owned))
                .collect()
        };
        let (paths, logins) = (list("paths"), list("logins"));
        let said = if applying {
            give_back(&paths, &logins, PARENT)?.to_json()
        } else {
            plan(&paths, &logins)
        };
        output::write(&(names::to_json(&dumps(&said, PRINTED)) + "\n"))?;
        Ok(OK)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_directory_above_is_that_of_the_text() {
        for (path, up) in [
            ("/tmp/x", "/tmp"),
            ("/x", "/"),
            ("x", ""),
            ("/a//b", "/a"),
            ("", ""),
        ] {
            assert_eq!(above(path), up, "{path}");
        }
    }
}
