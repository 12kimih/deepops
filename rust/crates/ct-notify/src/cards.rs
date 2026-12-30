//! The one look of every message the cluster posts in Slack: titles, parts, tables, small print.
//!
//! A title, a label and a fact's label follow one rule: "[qualifier] [subject]", a noun phrase
//! naming what the list holds, with no count, no unit and nothing in parentheses; how many is what
//! the list shows. What breaks it is refused ([`BadLabel`]).

use std::borrow::Cow;
use std::collections::BTreeMap;
use std::sync::OnceLock;

use ct_site::Site;
use ct_site::rules::Rule;
use ct_slurm::states::word;
use ct_text::Json;
use ct_text::chars::{decimal, is_space, is_word};
use ct_text::i18n::Language;
use ct_text::json::object;
use ct_text::text::repr;
use indexmap::IndexMap;

use crate::slack::text::table;
use crate::tables::{
    COLUMNS, DAY_LOGS, LANGUAGE, PEOPLE, SEVERITY, STATUS, STATUS_MESSAGES, TITLES,
};
use crate::{emoji, rich};

/// Slack takes ten fields a section.
const MAX_FACTS: usize = 10;
/// The people a status message's top list names, for a site that does not say.
const TOP: i64 = 10;
/// The people [`by_person`] names: the rest are in the thread.
const PEOPLE_SHOWN: usize = 20;

/// A label that breaks the rule of titles, or a section with too many facts.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum BadLabel {
    #[error("title {}: [qualifier] [subject], no count, unit or parentheses (cards.TITLES)", repr(.0))]
    Counted(String),
    #[error("{0} facts: a section holds at most {MAX_FACTS}")]
    TooMany(usize),
}

/// The status messages, by the report that posts each.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Report {
    Usage,
    Weekly,
    Monthly,
    Disk,
}

impl Report {
    pub const ALL: [Report; 4] = [Report::Usage, Report::Weekly, Report::Monthly, Report::Disk];

    /// Its name in the docs and the state files.
    pub fn key(self) -> &'static str {
        match self {
            Report::Usage => "usage",
            Report::Weekly => "weekly",
            Report::Monthly => "monthly",
            Report::Disk => "disk",
        }
    }

    /// Its message's title: its period's word, what it is the status of, then "usage".
    pub fn title(self) -> String {
        let found = STATUS_MESSAGES.iter().find(|(key, _)| *key == self.key());
        let (resource, period) = found.map_or(("", ""), |&(_, words)| words);
        let words = [period, resource, STATUS].into_iter();
        words
            .filter(|word| !word.is_empty())
            .collect::<Vec<_>>()
            .join(" ")
    }
}

/// The reports whose newest message stands pinned in the status channel, one of each, as the pins
/// are to stand, the top one first ([`crate::slack::Slack::pin_newest`]).
pub const PINNED_REPORTS: [Report; 4] =
    [Report::Usage, Report::Disk, Report::Weekly, Report::Monthly];

/// How bad an alert is, the worst first.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Severity {
    Critical,
    Warning,
    /// One that asks for nothing now.
    Info,
}

impl Severity {
    pub const ALL: [Severity; 3] = [Severity::Critical, Severity::Warning, Severity::Info];

    /// The label an alert has it by.
    pub fn key(self) -> &'static str {
        match self {
            Severity::Critical => "critical",
            Severity::Warning => "warning",
            Severity::Info => "info",
        }
    }

    /// The word a message says it by.
    pub fn word(self) -> &'static str {
        word(SEVERITY, self.key()).unwrap_or_default()
    }

    pub fn mark(self) -> &'static str {
        emoji::alert(self.key())
    }
}

/// The administrators' day logs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DayLog {
    /// What people are told.
    Notices,
    /// The bot's deletes.
    Deletes,
    /// Shared data the cleanup removed.
    Data,
    /// Shared data it would remove.
    DataPreview,
}

impl DayLog {
    pub const ALL: [DayLog; 4] = [
        DayLog::Notices,
        DayLog::Deletes,
        DayLog::Data,
        DayLog::DataPreview,
    ];

    /// What its days' messages are marked with, before the day.
    pub fn key(self) -> &'static str {
        match self {
            DayLog::Notices => "dm-log",
            DayLog::Deletes => "delete-log",
            DayLog::Data => "data-log",
            DayLog::DataPreview => "data-would-log",
        }
    }
}

/// A column of a status message's table.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Column<'a> {
    /// One of the table of columns, by its key.
    Of(&'a str),
    /// One headed by a thing's own name (a mount's path, a QoS), with its figures.
    Named(&'a str),
}

impl<'a> Column<'a> {
    fn header(self) -> (&'a str, bool) {
        match self {
            Column::Named(name) => (name, true),
            Column::Of(key) => {
                let found = COLUMNS.iter().find(|(own, _)| *own == key);
                debug_assert!(found.is_some(), "no column has the key {key}");
                found.map_or((key, false), |&(_, header)| header)
            }
        }
    }
}

static TEAMS: OnceLock<BTreeMap<String, String>> = OnceLock::new();

/// The teams of each person, for every message this process draws from here on; none on a cluster
/// without teams. A process says it once, before its first message.
pub fn set_teams(teams: BTreeMap<String, String>) {
    TEAMS.get_or_init(|| teams);
}

/// A person as every status message names one: with their team, where they have one.
pub fn person(login: &str) -> Cow<'_, str> {
    match TEAMS.get().and_then(|teams| teams.get(login)) {
        Some(team) if !team.is_empty() => format!("{login} ({team})").into(),
        _ => login.into(),
    }
}

/// The table of a status message, its figures set right and each person in it named with their
/// team ([`person`]).
pub fn grid(columns: &[Column<'_>], rows: &[Vec<String>]) -> String {
    let headers: Vec<(&str, bool)> = columns.iter().map(|column| column.header()).collect();
    let right = headers.iter().enumerate();
    let right: Vec<usize> = right
        .filter(|(_, (_, figures))| *figures)
        .map(|(at, _)| at)
        .collect();
    let names: Vec<&str> = headers.iter().map(|(name, _)| *name).collect();
    let people = |at: usize| {
        let column = columns.get(at);
        column.is_some_and(|column| matches!(column, Column::Of(key) if PEOPLE.contains(key)))
    };
    let cell = |(at, cell): (usize, &String)| {
        if people(at) {
            person(cell).into_owned()
        } else {
            cell.clone()
        }
    };
    let rows = rows
        .iter()
        .map(|row| row.iter().enumerate().map(cell).collect());
    table(&names, &rows.collect::<Vec<_>>(), &right)
}

/// The label, where it follows the rule of titles.
pub fn check_label(label: &str) -> Result<&str, BadLabel> {
    if is_counted(label) {
        return Err(BadLabel::Counted(label.to_owned()));
    }
    Ok(label)
}

/// Whether a label has a count with its unit, a number standing alone, or parentheses. A number
/// within a name (`gpu8:/scratch`) is the name's.
fn is_counted(label: &str) -> bool {
    const UNITS: [&str; 9] = ["명", "개", "대", "장", "건", "시간", "일", "%", "h"];
    let in_number = |c: char| c == ',' || c == '.' || decimal(c).is_some();
    let in_name = |c: char| is_word(c) || matches!(c, '.' | '/' | ':' | '-');
    let mut before = None;
    for (at, c) in label.char_indices() {
        if matches!(c, '(' | ')') {
            return true;
        }
        let beside = before.replace(c);
        if decimal(c).is_none() {
            continue;
        }
        let rest = label.get(at..).unwrap_or_default();
        let (number, tail) = rest.split_at(rest.find(|c| !in_number(c)).unwrap_or(rest.len()));
        let unit = tail.trim_start_matches(is_space);
        let counts = |name: &&str| {
            let after = unit.strip_prefix(*name);
            after.is_some_and(|after| *name != "h" || !after.starts_with(is_word))
        };
        // A comma ends a number that stands alone, whatever follows it.
        let ends = number.contains(',') || !tail.starts_with(in_name);
        let alone = !beside.is_some_and(in_name) && ends;
        if alone || UNITS.iter().any(counts) {
            return true;
        }
    }
    false
}

/// The title of a section or list by its key, then the place where the list is one place's:
/// `Usage by user: node1:/home`.
pub fn titled(key: &str, place: &str) -> String {
    let title = word(TITLES, key).unwrap_or_default();
    debug_assert!(!title.is_empty(), "no section or list has the key {key}");
    if place.is_empty() {
        title.to_owned()
    } else {
        format!("{title}: {place}")
    }
}

fn headed(name: &str, when: &str) -> Json {
    if when.is_empty() {
        rich::header(name)
    } else {
        rich::header(&format!("{name}  {when}"))
    }
}

/// The language the channels of a role are written in (`admin`, `status`, `help`, `announce`,
/// `dm`); English for one that is none of them.
pub fn language_of(role: &str) -> Language {
    match LANGUAGE.iter().find(|(own, _)| *own == role) {
        Some((_, "ko")) => Language::Korean,
        _ => Language::English,
    }
}

/// A message's header: a noun, then its date or time if given.
pub fn title(name: &str, when: &str) -> Result<Json, BadLabel> {
    Ok(headed(check_label(name)?, when))
}

/// The header of a notice the user docs wrote, as written there: held to the docs' own checks, not
/// to the rule of titles (it may name its day).
pub fn announcement(title: &str) -> Json {
    rich::header(title)
}

/// The header of a status message, with its date, time or period if given.
pub fn status(report: Report, when: &str) -> Json {
    headed(&format!("{} {}", emoji::REPORT, report.title()), when)
}

/// How many, as the first line of a body under a title: "1 address", "3 addresses".
pub fn counted(n: usize, one: &str, many: &str) -> String {
    format!("{n} {}", if n == 1 { one } else { many })
}

/// The day message of a day log with so many entries, and what more is below its first line.
pub fn day_log(log: DayLog, day: &str, count: usize, more: &[Json]) -> (String, Vec<Json>) {
    let found = DAY_LOGS.iter().find(|(key, _)| *key == log.key());
    let (name, one, many) = found.map_or(("", "", ""), |&(_, words)| words);
    let line = format!("{}, each in the thread", counted(count, one, many));
    let mut blocks = vec![headed(name, day)];
    blocks.extend(rich::blocks(&line));
    blocks.extend_from_slice(more);
    (format!("{name} {day}: {line}"), blocks)
}

/// The part of the notices' day message that says who keeps coming up: of (login, kind) each, a row
/// per person, the most notices first, with how many of each kind. None for none.
pub fn by_person(entries: &[(String, String)]) -> Vec<Json> {
    let mut people: IndexMap<&str, BTreeMap<&str, usize>> = IndexMap::new();
    for (login, kind) in entries {
        let kinds = people.entry(login).or_default();
        *kinds.entry(kind).or_default() += 1;
    }
    let mut people: Vec<_> = people
        .into_iter()
        .map(|(login, kinds)| (kinds.values().sum::<usize>(), login, kinds))
        .collect();
    people.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(b.1)));
    if people.is_empty() {
        return Vec::new();
    }
    let rows = people.iter().take(PEOPLE_SHOWN);
    let rows: Vec<Vec<String>> = rows
        .map(|(total, login, kinds)| {
            let mut kinds: Vec<_> = kinds.iter().collect();
            kinds.sort_by(|a, b| b.1.cmp(a.1).then(a.0.cmp(b.0)));
            let about: Vec<String> = kinds.iter().map(|(k, n)| format!("{k} {n}")).collect();
            vec![(*login).to_owned(), total.to_string(), about.join(", ")]
        })
        .collect();
    let mut pieces = vec![table(&["Person", "Notices", "About"], &rows, &[])];
    let more = people.len().saturating_sub(PEOPLE_SHOWN);
    if more > 0 {
        pieces.push(format!(
            "{} more in the thread",
            counted(more, "person", "people")
        ));
    }
    parted("By person", &pieces)
}

/// One part of a message: a divider above it, its label in bold, then its pieces (plain Markdown,
/// or a [`sub`]) with a blank line between each, so a reader sees where a part begins and where
/// each group within it does.
pub fn part<T: AsRef<str>>(label: &str, pieces: &[T]) -> Result<Vec<Json>, BadLabel> {
    Ok(parted(check_label(label)?, pieces))
}

fn parted<T: AsRef<str>>(label: &str, pieces: &[T]) -> Vec<Json> {
    let pieces = pieces.iter().map(AsRef::as_ref);
    let body: Vec<&str> = pieces.filter(|piece| !piece.is_empty()).collect();
    let mut out = vec![object([("type", "divider".into())])];
    out.extend(rich::blocks(&labelled(label, &body.join("\n\n"))));
    out
}

fn labelled(label: &str, body: &str) -> String {
    if body.is_empty() {
        format!("**{label}**")
    } else {
        format!("**{label}**\n{body}")
    }
}

/// A group within a part: its label in bold, its body below.
pub fn sub(label: &str, body: &str) -> Result<String, BadLabel> {
    Ok(labelled(check_label(label)?, body))
}

/// A label with its value, and the state whose mark stands before the value ("" for none).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Fact<'a> {
    pub label: &'a str,
    pub value: &'a str,
    pub state: &'a str,
}

/// Facts side by side, each label bold above its value.
pub fn facts(facts: &[Fact<'_>]) -> Result<Json, BadLabel> {
    if facts.len() > MAX_FACTS {
        return Err(BadLabel::TooMany(facts.len()));
    }
    let mut texts = Vec::with_capacity(facts.len());
    for Fact {
        label,
        value,
        state,
    } in facts
    {
        let label = check_label(label)?;
        texts.push(format!("**{label}**\n{}{value}", emoji::mark(state)));
    }
    Ok(rich::fields(&texts))
}

/// How many people a status message's top list names: the site's count, else ours.
pub fn top(site: &Site) -> i64 {
    let count = site.get("status_top").as_int();
    count.filter(|&n| n > 0).unwrap_or(TOP)
}

/// What a program tells the administrators beside what is wrong, each a line of Markdown, "" for
/// none.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Said<'a> {
    pub when: &'a str,
    /// What it means for people.
    pub effect: &'a str,
    /// The facts of the moment.
    pub now: &'a str,
    /// The one part that names a command.
    pub todo: &'a str,
}

/// What a program tells the administrators itself, its text and its blocks, read from the top as an
/// alert's message is: the state and what is wrong, in plain words, as the title; when; its effect
/// on people; the facts now; what to do.
pub fn call(severity: Severity, what: &str, said: &Said<'_>) -> (String, Vec<Json>) {
    let title = format!("{} {}: {what}", severity.mark(), severity.word());
    let mut lines = Vec::new();
    if !said.when.is_empty() {
        lines.push(said.when.to_owned());
    }
    for (lead, line) in [
        ("Effect", said.effect),
        ("Now", said.now),
        ("To do", said.todo),
    ] {
        if !line.is_empty() {
            lines.push(format!("**{lead}:** {line}"));
        }
    }
    let body = lines.join("\n");
    let mut blocks = vec![rich::header(&title)];
    blocks.extend(rich::blocks(&body));
    let plain = rich::plain(&body);
    let text = if plain.is_empty() {
        title
    } else {
        format!("{title}\n{plain}")
    };
    (text, blocks)
}

/// The part of a status message that names what it lacks, a bullet for each line of Markdown; none
/// for no line. Figures left out are said where the figures are, never in small print.
pub fn missing<T: AsRef<str>>(lines: &[T]) -> Vec<Json> {
    if lines.is_empty() {
        return Vec::new();
    }
    let lines: Vec<String> = lines
        .iter()
        .map(|line| format!("- {}", line.as_ref()))
        .collect();
    parted(&titled("missing", ""), &[lines.join("\n")])
}

/// The last line of a status message: the page with the same figures; none without one.
pub fn dashboard(url: &str) -> Vec<Json> {
    if url.is_empty() {
        return Vec::new();
    }
    vec![note(&format!("<{url}|Dashboard>"))]
}

/// Small print under a part: what a figure means, where it comes from.
pub fn note(text: &str) -> Json {
    rich::context(&[text])
}

/// A message to a person about a rule: the rule's title as its header, then the facts. It names no
/// command or page to look at. The text stays the notification's fallback.
pub fn notice(rule: &Rule, text: &str) -> (String, Vec<Json>) {
    let mut blocks = vec![rich::header(rule.title)];
    blocks.extend(rich::blocks(text));
    (text.to_owned(), blocks)
}

/// One message of several notices, in order: each rule's title once, then its texts.
pub fn notices(parts: &[(&Rule, &str)]) -> (String, Vec<Json>) {
    let mut by_rule: IndexMap<&str, (&Rule, Vec<&str>)> = IndexMap::new();
    for &(rule, text) in parts {
        let (_, texts) = by_rule.entry(rule.id).or_insert((rule, Vec::new()));
        texts.push(text);
    }
    let blocks = by_rule
        .values()
        .flat_map(|(rule, texts)| notice(rule, &texts.join("\n")).1);
    let blocks = blocks.collect();
    let texts: Vec<&str> = parts.iter().map(|&(_, text)| text).collect();
    (texts.join("\n"), blocks)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_title_of_ours_follows_the_rule() {
        let rules = ct_site::rules::RULES
            .iter()
            .map(|rule| rule.title.to_owned());
        let logs = DAY_LOGS.iter().map(|(_, (name, ..))| (*name).to_owned());
        let lists = TITLES.iter().map(|(_, title)| (*title).to_owned());
        let reports = Report::ALL.map(Report::title);
        for title in rules.chain(logs).chain(lists).chain(reports) {
            assert_eq!(check_label(&title), Ok(title.as_str()));
        }
    }

    #[test]
    fn every_report_and_day_log_is_in_the_tables() {
        assert_eq!(STATUS_MESSAGES.len(), Report::ALL.len());
        assert_eq!(DAY_LOGS.len(), DayLog::ALL.len());
        assert!(Report::ALL.iter().all(|report| report.title() != STATUS));
        let known = |log: DayLog| DAY_LOGS.iter().any(|(key, _)| *key == log.key());
        assert!(DayLog::ALL.into_iter().all(known));
    }
}
