//! Where people and projects stand against their levels, and the words for it.

use ct_site::facts::Site;
use ct_sys::time::{day, local, minute};
use ct_term::measure::{files, size};
use ct_text::i18n::{Language, say};
use ct_text::number::truncate;

use super::{Entry, Holder, Part, Report};

/// What an enforced hard limit does: the kernel refuses the write that would pass it, and a
/// client of NFS learns of it at a later write, fsync or close.
pub const REFUSED: &str = "쓰기 거부";
/// What the site does then, while its submit hold on disk is on.
pub const HELD: &str = "새 잡 제출 보류";
pub const RELEASED: &str = "한도 아래로 내려가면 해제";
/// How many parts of a project a message lists, the largest; the rest is a count.
const PARTS_SHOWN: usize = 10;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum What {
    Space,
    Files,
}

impl What {
    pub fn name(self) -> &'static str {
        match self {
            What::Space => "space",
            What::Files => "files",
        }
    }

    /// An amount of it, as every message writes it.
    pub fn figure(self, amount: f64, language: Language) -> String {
        match self {
            What::Space => size(amount),
            What::Files => files(amount, language),
        }
    }
}

/// A warning level only tells, a hard limit is the kernel's.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Kind {
    Hard,
    Warn,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::Hard => "hard",
            Kind::Warn => "warn",
        }
    }
}

/// A level that is passed.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Past {
    pub what: What,
    pub used: f64,
    pub level: f64,
    pub kind: Kind,
}

impl Entry {
    /// What of it is past its levels, the hard ones first; each thing once.
    pub fn past(&self) -> Vec<Past> {
        let levels = [
            (What::Space, self.used, self.hard, Kind::Hard),
            (What::Files, self.inodes, self.inode_hard, Kind::Hard),
            (What::Space, self.used, self.warn, Kind::Warn),
            (What::Files, self.inodes, self.inode_warn, Kind::Warn),
        ];
        let mut found: Vec<Past> = Vec::new();
        for (what, used, level, kind) in levels {
            let passed = match kind {
                // The kernel has refused the write that would pass it.
                Kind::Hard => used >= level,
                Kind::Warn => used > level,
            };
            if level != 0.0 && passed && !found.iter().any(|past| past.what == what) {
                found.push(Past {
                    what,
                    used,
                    level,
                    kind,
                });
            }
        }
        found
    }
}

/// Someone past a level, or an owner of a project past one.
#[derive(Debug, Clone)]
pub struct Row<'r> {
    pub holder: &'r Holder,
    pub entry: &'r Entry,
    /// The worst of the levels passed.
    pub worst: Past,
    /// Of a project: who answers for it.
    pub owner: Option<&'r str>,
}

/// The figures of a row, in no language.
#[derive(Debug, Clone, PartialEq)]
pub struct Amounts {
    pub place: String,
    pub past: Past,
    /// The hard limit of what is past, 0 for none.
    pub hard: f64,
}

/// A row in words.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Described {
    pub place: String,
    pub amount: String,
    /// Where the person stands. When a limit starts is said once, elsewhere.
    pub state: String,
}

impl Row<'_> {
    pub fn amounts(&self) -> Amounts {
        let hard = match self.worst.what {
            What::Space => self.entry.hard,
            What::Files => self.entry.inode_hard,
        };
        Amounts {
            place: self.holder.place.name(self.entry.shared),
            past: self.worst,
            hard,
        }
    }

    pub fn is_at_hard(&self) -> bool {
        self.worst.kind == Kind::Hard
    }

    pub fn describe(&self, language: Language) -> Described {
        let amounts = self.amounts();
        Described {
            place: amounts.place,
            amount: self.worst.what.figure(self.worst.used, language),
            state: level_text(self.worst, amounts.hard, self.entry.is_enforced(), language),
        }
    }

    /// How far past its level it is, "" for not past it.
    pub fn overage(&self, language: Language) -> String {
        let over = self.worst.used - self.worst.level;
        if over > 0.0 {
            self.worst.what.figure(over, language)
        } else {
            String::new()
        }
    }

    /// Its key in the record of the notices; the one at a hard limit says so.
    pub fn key(&self) -> String {
        let place = &self.holder.place;
        let (host, filesystem, name) = (&place.host, &place.filesystem, &self.holder.name);
        let hard = if self.is_at_hard() { " hard" } else { "" };
        match self.owner {
            Some(owner) => format!("{host} {filesystem} project {name} {owner}{hard}"),
            None => format!("{host} {filesystem} {name}{hard}"),
        }
    }

    /// Whether the person is told of it: at a hard limit the kernel enforces. A warning level
    /// and an announced limit are shown, never sent.
    pub fn is_told(&self) -> bool {
        self.is_at_hard() && self.entry.is_enforced()
    }

    /// The note to someone at an enforced limit, facts only; `holds` for a site that holds
    /// their new jobs too.
    pub fn message(&self, holds: bool) -> String {
        let language = Language::Korean;
        let Described {
            place,
            amount,
            state,
        } = self.describe(language);
        let mut lines = vec![format!("`{place}` 사용량 {amount}: {state}")];
        let over = self.overage(language);
        if !over.is_empty() {
            lines.push(format!("- 초과량: {over}"));
        }
        if self.amounts().hard != 0.0 {
            lines.push(format!("- 현재: {}", consequences(holds, language)));
        }
        lines.join("\n")
    }

    /// The note to an owner of a project at its limit: with the parts of it that are theirs.
    pub fn project_message(&self, report: &Report) -> String {
        let described = self.describe(Language::Korean);
        let (place, name) = (described.place, &self.holder.name);
        let (amount, state) = (described.amount, described.state);
        let mut lines = vec![format!(
            "`{place}` 프로젝트 `{name}` 사용량 {amount}: {state}"
        )];
        let mine = parts_of(report, self.holder, self.owner.unwrap_or_default());
        if !mine.is_empty() {
            let total = mine.iter().fold(0.0, |total, part| total + part.bytes);
            lines.push(format!("내 폴더 {}개 {}:", mine.len(), size(total)));
            let named = mine.iter().map(|part| (part.part.as_str(), part.bytes));
            lines.extend(part_lines(named));
        }
        lines.join("\n")
    }
}

/// The order of rows: at a hard limit first, then the most used, then by their places.
fn worst_first(rows: &mut [Row<'_>], site: &Site) {
    rows.sort_by(|one, other| {
        let by_level = one.worst.kind.cmp(&other.worst.kind);
        by_level
            .then_with(|| other.entry.used.total_cmp(&one.entry.used))
            .then_with(|| one.holder.order(site).cmp(&other.holder.order(site)))
            .then_with(|| one.owner.cmp(&other.owner))
    });
}

/// Everyone past a level, the worst first.
pub fn over_warn(report: &Report) -> Vec<Row<'_>> {
    let row = |(holder, entry)| {
        let worst = Entry::past(entry).first().copied()?;
        Some(Row {
            holder,
            entry,
            worst,
            owner: None,
        })
    };
    let mut rows: Vec<Row<'_>> = report.users.iter().filter_map(row).collect();
    worst_first(&mut rows, &report.site);
    rows
}

/// Every project past a level, once for each who answers for it (`only` theirs, when given). A
/// project nobody answers for has no row: its alert is the administrators'.
pub fn projects_owned<'r>(report: &'r Report, only: Option<&str>) -> Vec<Row<'r>> {
    let mut rows: Vec<Row<'r>> = Vec::new();
    for (holder, entry) in &report.projects {
        let Some(worst) = entry.past().first().copied() else {
            continue;
        };
        let owners = report.owners.get(holder).into_iter().flatten();
        let owners = owners.filter(|owner| only.is_none_or(|only| only == owner.as_str()));
        rows.extend(owners.map(|owner| Row {
            holder,
            entry,
            worst,
            owner: Some(owner),
        }));
    }
    worst_first(&mut rows, &report.site);
    rows
}

/// The parts of a project a person holds themselves, the largest first.
pub fn parts_of<'r>(report: &'r Report, project: &Holder, owner: &str) -> Vec<&'r Part> {
    let parts = report.parts.get(project).into_iter().flatten();
    parts
        .filter(|part| part.owner == owner && part.held == "person")
        .collect()
}

/// A bullet for each part, the first ones; the rest counted.
pub fn part_lines<'p>(parts: impl ExactSizeIterator<Item = (&'p str, f64)>) -> Vec<String> {
    let more = parts.len().saturating_sub(PARTS_SHOWN);
    let mut lines: Vec<String> = parts
        .take(PARTS_SHOWN)
        .map(|(part, bytes)| format!("- `{part}`: {}", size(bytes)))
        .collect();
    if more > 0 {
        lines.push(format!("- 외 {more}개"));
    }
    lines
}

/// Where someone stands, as a noun phrase: "한도 10T 도달" at an enforced limit, "초과" past it
/// (what was there before the limit came) or past one announced, and past a warning level that
/// with the limit beside it. Two amounts written alike are equal.
pub fn level_text(past: Past, hard: f64, enforced: bool, language: Language) -> String {
    let figure = |amount| past.what.figure(amount, language);
    let level = figure(past.level);
    if past.kind == Kind::Hard {
        let at = enforced && (past.used <= past.level || figure(past.used) == level);
        let message = if at {
            "한도 {level} 도달"
        } else {
            "한도 {level} 초과"
        };
        return say(language, message).replace("{level}", &level);
    }
    let mut text = say(language, "경고 수준 {level} 초과").replace("{level}", &level);
    if hard != 0.0 {
        text += &say(language, ", 한도 {hard}").replace("{hard}", &figure(hard));
    }
    text
}

/// What a hard limit does once enforced; with `holds` the site holds new jobs too.
pub fn consequences(holds: bool, language: Language) -> String {
    let refused = say(language, REFUSED);
    if !holds {
        return refused.to_owned();
    }
    let (held, released) = (say(language, HELD), say(language, RELEASED));
    format!("{refused}, {held} ({released})")
}

/// The moment an announced limit starts: its day, and its time too where it is not the day's
/// first minute.
pub fn starts_at(entry: &Entry) -> String {
    let at = local(truncate(entry.from));
    if (at.hour(), at.minute()) == (0, 0) {
        day(at)
    } else {
        minute(at)
    }
}

/// When an announced limit starts: "2026-12-09부터".
pub fn starts_text(entry: &Entry, language: Language) -> String {
    say(language, "{day}부터").replace("{day}", &starts_at(entry))
}

/// A day's change of a usage: +3.2G, -512M, 0, or new for one not counted a day ago.
pub fn change(now: f64, before: Option<f64>) -> String {
    let Some(before) = before else {
        return "new".to_owned();
    };
    let more = now - before;
    if more.abs() < 1_048_576.0 {
        return "0".to_owned();
    }
    let sign = if more > 0.0 { "+" } else { "" };
    format!("{sign}{}", size(more))
}

impl Report {
    /// The people counted on a place, the largest first.
    pub fn users_on(&self, place: &super::Place) -> Vec<(&str, &Entry)> {
        let users = self
            .users
            .iter()
            .filter(|(holder, _)| holder.place == *place);
        let mut users: Vec<(&str, &Entry)> = users
            .map(|(holder, entry)| (holder.name.as_str(), entry))
            .collect();
        users.sort_by(|one, other| {
            let by_use = other.1.used.total_cmp(&one.1.used);
            by_use.then_with(|| one.0.cmp(other.0))
        });
        users
    }

    /// The limits announced and not yet enforced: when each starts, and on which places.
    pub fn announced(&self, site: &Site) -> Vec<(String, Vec<String>)> {
        let mut moments: Vec<(i64, String, Vec<&super::Place>)> = Vec::new();
        for (holder, entry) in &self.users {
            if (entry.hard == 0.0 && entry.inode_hard == 0.0) || entry.is_enforced() {
                continue;
            }
            let starts = truncate(entry.from);
            match moments.iter_mut().find(|(from, ..)| *from == starts) {
                Some((_, _, places)) if places.contains(&&holder.place) => {}
                Some((_, _, places)) => places.push(&holder.place),
                None => moments.push((starts, starts_at(entry), vec![&holder.place])),
            }
        }
        moments.sort_by_key(|&(from, ..)| from);
        let named = |mut places: Vec<&super::Place>| {
            places.sort_by_cached_key(|place| place.order(site));
            places.into_iter().map(|place| self.name(place)).collect()
        };
        let each = moments.into_iter();
        each.map(|(_, said, places)| (said, named(places)))
            .collect()
    }
}
