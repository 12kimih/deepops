//! What moves: the numbers of the accounts, their groups and their ranges of subordinate IDs.

use std::collections::BTreeMap;

use ct_sys::exits::Failure;
use ct_sys::output;
use ct_text::Json;
use ct_text::json::object;

use super::config::{Config, Range};
use super::databases::{Database, Databases, Entry};
use super::sorted;

/// An account or a group that gets another number.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Named {
    name: String,
    old: u32,
    new: u32,
}

/// A range that starts at another number, as long as it was.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Shift {
    start: u32,
    count: u32,
    new: u32,
}

/// Everything that moves, and why it may not.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Moves {
    accounts: Vec<Named>,
    groups: Vec<Named>,
    subuids: Vec<Shift>,
    subgids: Vec<Shift>,
    /// The ranges as the roster has them.
    ranges: Vec<(String, Range)>,
    pub(super) refused: Vec<String>,
}

/// The new number of each old one.
#[derive(Debug, Clone)]
pub(super) struct Mapper {
    ids: BTreeMap<u32, u32>,
    ranges: Vec<Shift>,
}

impl Mapper {
    fn new(named: &[Named], ranges: &[Shift]) -> Self {
        // A range that only grows moves no number.
        let moved = ranges.iter().filter(|range| range.start != range.new);
        let mut ranges: Vec<Shift> = moved.copied().collect();
        ranges.sort_unstable();
        Mapper {
            ids: by_old(named),
            ranges,
        }
    }

    /// None for a number that stays.
    pub(super) fn new_of(&self, number: u32) -> Option<u32> {
        if let Some(new) = self.ids.get(&number) {
            return Some(*new);
        }
        self.ranges.iter().find_map(|range| {
            let at = number.checked_sub(range.start)?;
            (at < range.count).then(|| range.new.checked_add(at))?
        })
    }
}

/// Both kinds of number, as the walk maps them.
pub(super) struct Numbers {
    pub(super) uids: Mapper,
    pub(super) gids: Mapper,
}

fn by_old(moves: &[Named]) -> BTreeMap<u32, u32> {
    moves.iter().map(|each| (each.old, each.new)).collect()
}

fn found<'a, T>(list: &'a [(String, T)], name: &str) -> Option<&'a T> {
    let mut own = list.iter().filter(|(key, _)| key == name);
    own.next().map(|(_, value)| value)
}

/// The entries of a file whose wanted number is another than theirs.
fn moved(now: &Databases, database: Database, wanted: impl Fn(&str) -> Option<u32>) -> Vec<Named> {
    let named = |entry: &Entry| {
        let new = wanted(entry.name()).filter(|new| *new != entry.first())?;
        Some(Named {
            name: entry.name().to_owned(),
            old: entry.first(),
            new,
        })
    };
    now.entries(database).filter_map(named).collect()
}

/// Why a number cannot be had: something holds it that is not moved.
fn held(now: &Databases, database: Database, moves: &[Named], refused: &mut Vec<String>) {
    let (kind, what) = match database {
        Database::Passwd => ("UID", ""),
        _ => ("GID", "group "),
    };
    let ids = by_old(moves);
    for entry in now.entries(database) {
        let number = entry.first();
        let wanted: Vec<&str> = moves
            .iter()
            .filter(|each| each.new == number)
            .map(|each| each.name.as_str())
            .collect();
        // One whose own move another of the same old number replaced wants nothing here.
        if !ids.contains_key(&number) && ids.values().any(|new| *new == number) {
            refused.push(format!(
                "{kind} {number} is wanted by {} and held by {what}{}, which is not moved",
                wanted.join(", "),
                entry.name()
            ));
        }
    }
}

impl Moves {
    /// The numbers as the roster wants them; nothing that already matches.
    pub(super) fn new(config: &Config, now: &Databases) -> Self {
        let person = |name: &str| found(&config.people, name);
        let accounts = moved(now, Database::Passwd, |name| {
            person(name).map(|person| person.uid)
        });
        let groups = moved(now, Database::Group, |name| {
            let own = person(name).map(|person| person.gid);
            own.or_else(|| found(&config.groups, name).copied())
        });
        let mut refused = Vec::new();
        held(now, Database::Passwd, &accounts, &mut refused);
        let gids = by_old(&groups);
        let mut holders: BTreeMap<u32, Vec<&str>> = BTreeMap::new();
        for entry in now.entries(Database::Group) {
            holders.entry(entry.first()).or_default().push(entry.name());
        }
        for (gid, names) in holders {
            // A file's group is a number: whose, no one can tell.
            if gids.contains_key(&gid) && names.len() > 1 {
                refused.push(format!(
                    "GID {gid} is held by several groups ({}); one moves",
                    names.join(", ")
                ));
            }
        }
        held(now, Database::Group, &groups, &mut refused);
        let subuids = shifts(now, Database::Subuid, &config.subids, &mut refused);
        let subgids = shifts(now, Database::Subgid, &config.subids, &mut refused);
        Moves {
            accounts,
            groups,
            subuids,
            subgids,
            ranges: config.subids.clone(),
            refused,
        }
    }

    pub(super) fn is_empty(&self) -> bool {
        self.accounts.is_empty()
            && self.groups.is_empty()
            && self.subuids.is_empty()
            && self.subgids.is_empty()
    }

    /// The accounts' numbers, old and new, in the order of the old.
    pub(super) fn uids(&self) -> BTreeMap<u32, u32> {
        by_old(&self.accounts)
    }

    pub(super) fn uid_map(&self) -> Mapper {
        Mapper::new(&self.accounts, &self.subuids)
    }

    pub(super) fn gid_map(&self) -> Mapper {
        Mapper::new(&self.groups, &self.subgids)
    }

    /// The new numbers of an entry, None for each that stays.
    pub(super) fn renumbered(&self, database: Database, entry: &Entry) -> [Option<u32>; 2] {
        // Of two that share an old number the last, as in the map the walk goes by.
        let of = |moves: &[Named], number: u32| {
            let own = moves.iter().rfind(|each| each.old == number);
            own.map(|each| each.new)
        };
        // Its owner's line by the name, not by where it starts: two may start at one number.
        let range = || {
            let own = found(&self.ranges, entry.name());
            [own.map(|range| range.start), own.map(|range| range.count)]
        };
        match database {
            Database::Passwd => [
                of(&self.accounts, entry.first()),
                of(&self.groups, entry.second()),
            ],
            Database::Group => [of(&self.groups, entry.first()), None],
            Database::Subuid | Database::Subgid => range(),
        }
    }

    /// The plan as the record keeps it.
    pub(super) fn to_json(&self) -> Json {
        let ids = |moves: &[Named]| {
            let numbers = by_old(moves).into_iter();
            Json::Map(
                numbers
                    .map(|(old, new)| (old.to_string(), i64::from(new).into()))
                    .collect(),
            )
        };
        let mut out = self.lists();
        if let Json::Map(map) = &mut out {
            map.insert("uids", ids(&self.accounts));
            map.insert("gids", ids(&self.groups));
        }
        out
    }

    fn lists(&self) -> Json {
        let named = |moves: &[Named]| {
            let one = |each: &Named| {
                let [old, new] = [each.old, each.new].map(i64::from);
                Json::List(vec![each.name.as_str().into(), old.into(), new.into()])
            };
            Json::List(moves.iter().map(one).collect())
        };
        let shifts = |moves: &[Shift]| {
            let one = |each: &Shift| {
                let numbers = [each.start, each.count, each.new].map(i64::from);
                Json::from(numbers.to_vec())
            };
            Json::List(moves.iter().map(one).collect())
        };
        object([
            ("accounts", named(&self.accounts)),
            ("groups", named(&self.groups)),
            ("subuids", shifts(&self.subuids)),
            ("subgids", shifts(&self.subgids)),
            ("refused", self.refused.clone().into()),
        ])
    }

    pub(super) fn show(&self) -> Result<(), Failure> {
        output::write(&(sorted(&self.lists()) + "\n"))
    }
}

/// The ranges of a file that move, and in `refused` why one may not.
fn shifts(
    now: &Databases,
    database: Database,
    subids: &[(String, Range)],
    refused: &mut Vec<String>,
) -> Vec<Shift> {
    let name = database.name();
    let (mut moves, mut kept, mut wanted) = (Vec::new(), Vec::new(), Vec::new());
    for entry in now.entries(database) {
        let (owner, start, count) = (entry.name(), entry.first(), entry.second());
        match found(subids, owner) {
            None => kept.push((owner, start, count)),
            Some(want) if (start, count) == (want.start, want.count) => {}
            Some(want) => {
                if count > want.count {
                    refused.push(format!(
                        "/etc/{name}: {owner} has {count} IDs, more than the {} wanted",
                        want.count
                    ));
                }
                let new = want.start;
                moves.push(Shift { start, count, new });
                wanted.push(*want);
            }
        }
    }
    for (owner, start, count) in kept {
        let end = |start: u32, count: u32| u64::from(start) + u64::from(count);
        for want in &wanted {
            if u64::from(want.start) < end(start, count)
                && u64::from(start) < end(want.start, want.count)
            {
                refused.push(format!(
                    "/etc/{name}: the range wanted from {} overlaps {owner}'s, which is not moved",
                    want.start
                ));
            }
        }
    }
    moves
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbers_that_swap_move_once_each_and_ranges_by_their_start() {
        let named = |old, new| Named {
            name: String::new(),
            old,
            new,
        };
        let range = Shift {
            start: 100_000,
            count: 65_536,
            new: 300_000,
        };
        let map = Mapper::new(&[named(1001, 1002), named(1002, 1001)], &[range]);
        for (old, new) in [
            (1001, Some(1002)),
            (1002, Some(1001)),
            (1003, None),
            (99_999, None),
            (100_000, Some(300_000)),
            (165_535, Some(365_535)),
            (165_536, None),
        ] {
            assert_eq!(map.new_of(old), new, "{old}");
        }
    }
}
