//! What a file system's quotas say of each account, and whose limits are not the program's.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;

use ct_sys::exits::Failure;
use ct_sys::{accounts, shares};
use ct_text::number;
use ct_text::text::{all_digits, repr};
use indexmap::IndexMap;

use super::commands::run;
use super::config::Config;
use super::scale;
use crate::fault::{Error, listed};
use crate::names;

const MOUNTS: &str = "/proc/self/mounts";
/// The columns read of `repquota -O csv`.
const COLUMNS: [&str; 6] = [
    "BlockUsed",
    "BlockSoftLimit",
    "BlockHardLimit",
    "FileUsed",
    "FileSoftLimit",
    "FileHardLimit",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Kind {
    Ext4,
    Xfs,
    /// IBM Storage Scale.
    Gpfs,
}

/// A file system in the mount table.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Mount {
    pub(super) device: String,
    /// None for a type without quotas this program knows.
    pub(super) kind: Option<Kind>,
    pub(super) fstype: String,
    pub(super) options: Vec<String>,
}

impl Mount {
    pub(super) fn has(&self, option: &str) -> bool {
        self.options.iter().any(|own| own == option)
    }

    pub(super) fn has_any(&self, options: &[&str]) -> bool {
        options.iter().any(|option| self.has(option))
    }
}

/// The mount in use at a mount point: the last of several.
fn mount_in(table: &str, point: &str) -> Option<Mount> {
    // Cut as the kernel writes it (ct_sys::mounts::mounts).
    table.split('\n').rev().find_map(|line| {
        let fields: Vec<&str> = line.split(' ').collect();
        let [device, own, fstype, options, ..] = fields.as_slice() else {
            return None;
        };
        (ct_sys::mounts::unescaped(own) == point).then(|| Mount {
            device: ct_sys::mounts::unescaped(device),
            kind: match *fstype {
                "ext4" => Some(Kind::Ext4),
                "xfs" => Some(Kind::Xfs),
                "gpfs" => Some(Kind::Gpfs),
                _ => None,
            },
            fstype: (*fstype).to_owned(),
            options: options.split(',').map(str::to_owned).collect(),
        })
    })
}

fn found(point: &str) -> Result<Option<Mount>, Error> {
    let table = fs::read(MOUNTS).map_err(|error| Error::at(MOUNTS, error))?;
    Ok(mount_in(&String::from_utf8_lossy(&table), point))
}

/// The mount at a mount point, refused where there is none.
pub(super) fn mounted(point: &str) -> Result<Mount, Error> {
    found(point)?.ok_or_else(|| Error::Refused(format!("{point} is not mounted")))
}

/// What an account uses and may use: blocks in KiB, a limit of 0 for none.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct Row {
    pub(super) blocks: i64,
    pub(super) block_soft: i64,
    pub(super) block_hard: i64,
    pub(super) files: i64,
    pub(super) file_soft: i64,
    pub(super) file_hard: i64,
}

impl Row {
    /// Whether the limits are these hard ones and no soft ones.
    pub(super) fn holds(&self, block_hard: i64, file_hard: i64) -> bool {
        (self.block_soft, self.block_hard) == (0, block_hard)
            && (self.file_soft, self.file_hard) == (0, file_hard)
    }

    pub(super) fn limited(&self) -> bool {
        !self.holds(0, 0)
    }
}

/// An account's row, and whether the limit in it is its own: on Storage Scale one set for the
/// user, even one of none; elsewhere any.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Account {
    pub(super) row: Row,
    pub(super) own: bool,
}

/// The records of a CSV text: fields apart by commas, one in quotes may hold anything.
fn csv(text: &str) -> Vec<Vec<String>> {
    let (mut rows, mut row, mut field) = (Vec::new(), Vec::new(), String::new());
    let (mut quoted, mut begun) = (false, false);
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '"' if quoted && chars.peek() == Some(&'"') => field.extend(chars.next()),
            '"' if quoted => quoted = false,
            '"' if field.is_empty() => (quoted, begun) = (true, true),
            c if quoted => field.push(c),
            ',' => {
                row.push(std::mem::take(&mut field));
                begun = true;
            }
            '\n' | '\r' => {
                if begun || !field.is_empty() {
                    row.push(std::mem::take(&mut field));
                }
                // The end of a line of CR LF is one end.
                if c == '\n' || chars.peek() != Some(&'\n') {
                    rows.push(std::mem::take(&mut row));
                }
                begun = false;
            }
            c => field.push(c),
        }
    }
    if begun || !field.is_empty() {
        row.push(field);
        rows.push(row);
    }
    rows
}

/// The rows of `repquota -v -O csv`, by name or number. A column repquota no longer prints, or a
/// row cut short, is an error, never a 0: a limit read as none would be set again on every run.
pub(super) fn report(text: &str) -> Result<IndexMap<String, Row>, Error> {
    let mut rows = csv(text).into_iter();
    let head = rows.next().unwrap_or_default();
    let place = |name: &str| head.iter().rposition(|own| own == name);
    let missing: Vec<&str> = COLUMNS
        .into_iter()
        .filter(|name| place(name).is_none())
        .collect();
    if !missing.is_empty() {
        if ct_text::text::strip(text).is_empty() {
            return Ok(IndexMap::new());
        }
        return Err(Error::Refused(format!(
            "repquota -O csv printed no {} column: {}",
            missing.join(", "),
            listed(&head)
        )));
    }
    let named = ["User", "Project", "Name"].map(place);
    let mut out = IndexMap::new();
    for row in rows.filter(|row| !row.is_empty()) {
        let field = |place: Option<usize>| place.and_then(|place| row.get(place));
        let name = named
            .into_iter()
            .filter_map(field)
            .find(|name| !name.is_empty())
            .map_or("", |name| name.trim_start_matches('#'));
        if name.is_empty() {
            continue;
        }
        // Half a line of a repquota that was killed: its limits are not known, and never none.
        let empty = |column: &&str| field(place(column)).is_none_or(String::is_empty);
        if row.len() < head.len() || COLUMNS.iter().any(empty) {
            return Err(Error::Refused(format!(
                "repquota -O csv printed a row cut short: {name}"
            )));
        }
        let figure = |column: &str| {
            let text = field(place(column)).map_or("", String::as_str);
            number::parse_int(text).ok_or_else(|| {
                Error::Broken(format!(
                    "invalid literal for int() with base 10: {}",
                    repr(text)
                ))
            })
        };
        let row = Row {
            blocks: figure("BlockUsed")?,
            block_soft: figure("BlockSoftLimit")?,
            block_hard: figure("BlockHardLimit")?,
            files: figure("FileUsed")?,
            file_soft: figure("FileSoftLimit")?,
            file_hard: figure("FileHardLimit")?,
        };
        out.insert(name.to_owned(), row);
    }
    Ok(out)
}

/// The login of a number, or the number where no account has it.
pub(super) fn login(uid: u32) -> String {
    accounts::by_uid(uid).map_or_else(|| uid.to_string(), |user| user.name)
}

/// Rows by login. Each number is asked for by itself: a directory service lists nobody when
/// asked for all, so repquota's own naming leaves its people as numbers. A number no account
/// has stays, but only while the database answers for the people known: when none of them is
/// found either it is down, and nobody is reported under a number.
pub(super) fn named<T>(
    mount: &str,
    rows: IndexMap<String, T>,
    known: &BTreeSet<&str>,
) -> Result<BTreeMap<String, T>, Error> {
    let mut out = BTreeMap::new();
    for (name, row) in rows {
        let name = match number::parse_int(&name).filter(|_| all_digits(&name)) {
            Some(uid) => u32::try_from(uid).map_or_else(|_| uid.to_string(), login),
            None => name,
        };
        out.insert(name, row);
    }
    let mut unnamed: Vec<(i64, &str)> = out
        .keys()
        .filter(|name| all_digits(name))
        .filter_map(|name| Some((number::parse_int(name)?, name.as_str())))
        .collect();
    let answers = || known.iter().any(|login| accounts::by_name(login).is_some());
    if unnamed.is_empty() || known.is_empty() || answers() {
        return Ok(out);
    }
    unnamed.sort_unstable();
    let first: Vec<&str> = unnamed.iter().take(5).map(|(_, name)| *name).collect();
    let asked: Vec<&str> = known.iter().take(3).copied().collect();
    Err(Error::NobodyNamed(format!(
        "{mount}: no account found for uid {}{} nor for {}: the account database does not answer (sssd?); nothing reported under a number, the next run tries again",
        first.join(", "),
        if unnamed.len() > 5 { " ..." } else { "" },
        asked.join(", ")
    )))
}

/// Each account of a file system's user quotas, by login.
pub(super) fn held(mount: &str, config: &Config) -> Result<BTreeMap<String, Account>, Error> {
    let known = config.known_logins();
    let rows = match found(mount)? {
        Some(Mount {
            device,
            kind: Some(Kind::Gpfs),
            ..
        }) => scale::rows(&device)?,
        _ => report(&run(&["repquota", "-u", "-v", "-n", "-O", "csv", mount])?)?
            .into_iter()
            .map(|(name, row)| {
                let own = row.limited();
                (name, Account { row, own })
            })
            .collect(),
    };
    named(mount, rows, &known)
}

/// The accounts with a limit of their own that the program leaves as it is: nobody it is given
/// (a service's or a vendor's account, a number no roster names). Numbers last.
pub(super) fn left_as_is(
    accounts: &BTreeMap<String, Account>,
    config: &Config,
    mount: &str,
) -> Vec<String> {
    let people = config.people(mount);
    let left = accounts.iter().filter(|(login, account)| {
        account.own && !people.contains_key(*login) && !config.release.contains(*login)
    });
    let mut names: Vec<String> = left.map(|(login, _)| login.clone()).collect();
    names.sort_by_cached_key(|name| {
        let digits = all_digits(name);
        let number = number::parse_int(name).filter(|_| digits).unwrap_or(0);
        (digits, number, name.clone())
    });
    names
}

pub(super) fn left_line(mount: &str, logins: &[String]) -> String {
    format!(
        "{mount}: not a person, left as it is: {}",
        logins.join(", ")
    )
}

/// Whether there is anything at a path, a link's target counted.
pub(super) fn exists(path: &str) -> Result<bool, Failure> {
    shares::exists(&names::path(path))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_field_in_quotes_holds_commas_quotes_and_line_ends() {
        let rows = csv("a,\"b,\"\"c\"\"\nd\",e\r\n\n,\n\"\"\nlast");
        let expected: &[&[&str]] = &[&["a", "b,\"c\"\nd", "e"], &[], &["", ""], &[""], &["last"]];
        assert_eq!(rows, expected);
    }

    #[test]
    fn the_last_mount_at_a_point_is_the_one_in_use() {
        let table = "/dev/a /x ext4 rw 0 0\n/dev/b /x\\040y xfs rw,usrquota 0 0\n/dev/c /x xfs rw,quota 0 0\nshort /x\n";
        let mount = mount_in(table, "/x").unwrap();
        assert_eq!(
            (mount.device.as_str(), mount.kind),
            ("/dev/c", Some(Kind::Xfs))
        );
        assert!(mount_in(table, "/x y").unwrap().has("usrquota"));
        assert_eq!(mount_in(table, "/y"), None);
    }
}
