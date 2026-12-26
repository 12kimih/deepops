//! Each person's list file: what of theirs is due to go, and when.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs::File;
use std::io::{Read as _, Write as _};
use std::os::fd::OwnedFd;

use ct_sys::time;
use ct_text::number::{general, truncate};
use nix::errno::Errno;
use nix::fcntl::{OFlag, openat, renameat};
use nix::sys::stat::{Mode as Permissions, fchmod};
use nix::unistd::{Uid, UnlinkatFlags, fchown, unlinkat};

use super::config::Config;
use super::plan::{Entry as Planned, Plan};
use super::say;
use super::tree::{Entry, Kind, open_for_list};
use crate::bot_serve::joined;
use crate::fault::Error;
use crate::names;

const HEADER: &str = "# scratch space purge list";
/// The date of an entry that has none.
pub(super) const NO_DATE: &str = "-";
/// Names tried for a new list before its directory is given up.
const TRIES: usize = 10;

/// A path on one line, whoever reads or shows it: a backslash, a tab, a newline and a carriage
/// return as `\\`, `\t`, `\n` and `\r`; any other control character, and the two separators
/// Python ends a line at, as `\xNN` or `\uNNNN`, so no name steers a terminal either.
pub(super) fn escape(path: &str) -> String {
    let mut out = String::with_capacity(path.len());
    for c in path.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\0'..='\x1f' | '\x7f'..='\u{9f}' => {
                out.extend(["\\x", &format!("{:02x}", u32::from(c))]);
            }
            '\u{2028}' | '\u{2029}' => {
                out.extend(["\\u", &format!("{:04x}", u32::from(c))]);
            }
            c => out.push(c),
        }
    }
    out
}

/// The character that so many digits after an `x` or a `u` stand for, and what follows them.
fn numbered(text: &str, digits: usize) -> Option<(char, &str)> {
    let (number, rest) = text.split_at_checked(digits)?;
    let plain = |b: u8| b.is_ascii_digit() || (b'a'..=b'f').contains(&b);
    let number = Some(number).filter(|number| number.bytes().all(plain))?;
    let c = u32::from_str_radix(number, 16)
        .ok()
        .and_then(char::from_u32);
    Some((c?, rest))
}

/// The path [`escape`] wrote; a backslash before anything else is that alone.
pub(super) fn unescape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some((before, tail)) = rest.split_once('\\') {
        out.push_str(before);
        let mut chars = tail.chars();
        let Some(c) = chars.next() else {
            out.push('\\');
            return out;
        };
        let after = chars.as_str();
        let long = match c {
            'x' => numbered(after, 2),
            'u' => numbered(after, 4),
            _ => None,
        };
        let short = match c {
            't' => '\t',
            'n' => '\n',
            'r' => '\r',
            other => other,
        };
        let (c, after) = long.unwrap_or((short, after));
        out.push(c);
        rest = after;
    }
    out + rest
}

/// A unit as the run says it: a folder with its files counted.
pub(super) fn label(path: &str, entry: &Planned) -> String {
    let path = escape(path);
    if entry.directory {
        format!("{path}/ ({} files)", entry.files)
    } else {
        path
    }
}

/// What of one person's a list has.
#[derive(Default)]
struct Mine<'p> {
    entries: Vec<(&'p Planned, String)>,
    /// Files deferred once for running jobs.
    held: i64,
}

fn text(config: &Config, mut mine: Mine<'_>, now: f64) -> String {
    let fill = config.fill;
    let level = fill.map_or(String::new(), |fill| {
        format!(" above_fill={}", general(fill.above, 6))
    });
    let mut lines = vec![
        format!(
            "{HEADER}, written {}",
            time::minute(time::local(truncate(now)))
        ),
        format!(
            "# stale_days={} grace_days={} mode={} clock={}{level}",
            config.stale_days,
            config.grace_days,
            config.mode,
            config.clock_name()
        ),
        "# An entry with a DATE goes then unless used before (read or written). A PATH ending in /"
            .to_owned(),
        "# is a folder: it goes whole, with its FILES files, and using any file in it keeps it"
            .to_owned(),
        "# whole. `usage storage` shows the list with what was used since. DATE<TAB>BYTES<TAB>FILES<TAB>PATH"
            .to_owned(),
    ];
    if let Some(fill) = fill {
        lines.push(format!(
            "# While the filesystem is over {}% full the entries unused longest get a DATE, {} days ahead, and you a DM. -: no DATE, nothing goes.",
            general(100.0 * fill.above, 6),
            config.grace_days
        ));
    }
    if !config.acts() {
        lines.push(format!(
            "# The cleanup is on {}: nothing is removed. DATE is when it would go.",
            config.mode
        ));
    }
    if mine.held != 0 {
        lines.push(format!(
            "# {} were deferred once because you had running jobs: they go on their date even if jobs still run then, unless used.",
            mine.held
        ));
    }
    let due = |entry: &Planned| entry.due.filter(|&due| due != 0.0);
    // The earliest first, those without a date last.
    mine.entries.sort_by(|a, b| {
        let at = |entry| due(entry).unwrap_or(f64::INFINITY);
        at(a.0).total_cmp(&at(b.0)).then_with(|| a.1.cmp(&b.1))
    });
    for (entry, path) in &mine.entries {
        let date = due(entry).map_or_else(
            || NO_DATE.to_owned(),
            |due| time::day(time::local(truncate(due))),
        );
        lines.push(format!(
            "{date}\t{}\t{}\t{}",
            entry.bytes,
            entry.files,
            escape(path)
        ));
    }
    lines.join("\n") + "\n"
}

/// Writes each active person's list, or takes it away where nothing of theirs is listed.
pub(super) fn write_all(config: &Config, plan: &Plan, now: f64) -> Result<(), Error> {
    let mut people: BTreeMap<&str, Mine<'_>> = BTreeMap::new();
    for (path, entry) in plan {
        let mine = people.entry(&entry.user).or_default();
        let slash = if entry.directory { "/" } else { "" };
        mine.entries.push((entry, format!("{path}{slash}")));
        if entry.deferred().is_some() {
            mine.held += entry.files;
        }
    }
    for (login, &uid) in &config.people {
        let mine = people.remove(login.as_str());
        let list = mine.map(|mine| text(config, mine, now));
        let written = put(config, login, uid, list.as_deref());
        if let Err(error) = written {
            say(&format!("could not write the list of {login}: {error}"))?;
        }
    }
    Ok(())
}

fn put(config: &Config, login: &str, uid: i64, list: Option<&str>) -> Result<(), Error> {
    let path = joined(&config.root, login);
    if Entry::at(&path)?.kind() != Kind::Directory {
        return Ok(());
    }
    let directory = open_for_list(&path)?;
    let name = &config.list_name;
    let Some(list) = list else {
        let removed = unlinkat(
            &directory,
            names::os(name).as_os_str(),
            UnlinkatFlags::NoRemoveDir,
        );
        return match removed {
            Ok(()) | Err(Errno::ENOENT) => Ok(()),
            Err(error) => Err(Error::at(name, error)),
        };
    };
    write(&directory, &path, name, list, uid)
}

/// Puts a list in an open directory: a new file made in the directory itself, following no link
/// its owner may have put there, given to them and renamed over the name.
fn write(directory: &OwnedFd, path: &str, name: &str, list: &str, uid: i64) -> Result<(), Error> {
    let (temporary, mut file) = create(directory, path, name)?;
    let owner = u32::try_from(uid).map(Uid::from_raw).ok();
    let filled = file
        .write_all(&names::bytes(list))
        .and_then(|()| file.sync_all())
        .and_then(|()| Ok(fchown(&file, owner, None)?))
        .and_then(|()| Ok(fchmod(&file, READABLE)?))
        .map_err(Error::unnamed)
        .and_then(|()| {
            let target = names::os(name);
            renameat(
                directory,
                temporary.as_os_str(),
                directory,
                target.as_os_str(),
            )
            .map_err(|error| Error::System {
                paths: vec![names::text(&temporary), name.to_owned()],
                error: error.into(),
            })
        });
    if filled.is_err() {
        // The failure itself is what is said; a leftover is a dot file nothing reads.
        _ = unlinkat(directory, temporary.as_os_str(), UnlinkatFlags::NoRemoveDir);
    }
    filled
}

/// Everybody reads a list; its owner may change it.
const READABLE: Permissions = Permissions::S_IRUSR
    .union(Permissions::S_IWUSR)
    .union(Permissions::S_IRGRP)
    .union(Permissions::S_IROTH);

fn create(directory: &OwnedFd, path: &str, name: &str) -> Result<(OsString, File), Error> {
    let flags =
        OFlag::O_WRONLY | OFlag::O_CREAT | OFlag::O_EXCL | OFlag::O_NOFOLLOW | OFlag::O_CLOEXEC;
    for _ in 0..TRIES {
        let temporary = names::os(&format!(".{name}.{}", random()?));
        match openat(directory, temporary.as_os_str(), flags, READABLE) {
            Ok(file) => return Ok((temporary, File::from(file))),
            Err(Errno::EEXIST) => {}
            Err(error) => return Err(Error::at(&names::text(&temporary), error)),
        }
    }
    Err(Error::unnamed(std::io::Error::other(format!(
        "{path}: no temporary name for {name}"
    ))))
}

/// Twelve digits nobody can tell before: a name the directory's owner cannot have taken.
fn random() -> Result<String, Error> {
    const SOURCE: &str = "/dev/urandom";
    let mut bytes = [0_u8; 6];
    File::open(SOURCE)
        .and_then(|mut source| source.read_exact(&mut bytes))
        .map_err(|error| Error::at(SOURCE, error))?;
    let halves = bytes.iter().flat_map(|byte| [byte >> 4, byte & 15]);
    Ok(halves
        .filter_map(|half| char::from_digit(half.into(), 16))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_escaped_path_comes_back() {
        let odd = "a\rb\u{b}c\u{1c}d\u{85}e\u{2028}f\u{2029}\u{1b}[31m\\x41\\u0041";
        for path in ["a\\b", "tab\tand\nline", "\\", "\\n", "학습", odd] {
            let line = escape(path);
            assert_eq!(ct_text::text::lines(&line), [line.as_str()]);
            assert!(!line.contains(char::is_control));
            assert_eq!(unescape(&line), path);
        }
        assert_eq!(unescape("\\xz\\u12\\q\\"), "xzu12q\\");
    }
}
