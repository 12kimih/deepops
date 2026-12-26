//! A person against the disk rule: every filesystem they are counted on, and the projects they
//! answer for or hold a part of, as the notices and the submit hold judge them.

use ct_site::facts::Site;
use ct_term::measure::{files, size};
use ct_text::i18n::{Language, say};

use super::{
    Entry, Holder, Part as Share, REFUSED, Report, Row as Past, consequences, parts_of, starts_text,
};
use crate::idle::Unmeasured;
use crate::rules::{Asked, Part, Row, State, Unread};

const RULE: &str = "disk";

/// An amount of space and of files, each where there is one: "2.5T, 파일 294,099개".
pub fn amounts_text(space: f64, inodes: f64, language: Language) -> String {
    let mut texts = Vec::new();
    if space != 0.0 || inodes == 0.0 {
        texts.push(size(space));
    }
    if inodes != 0.0 {
        texts.push(files(inodes, language));
    }
    texts.join(", ")
}

/// A place's limits on space and files, "" without one; with `dated` the day an announced one
/// starts.
fn limit(entry: &Entry, dated: bool, language: Language) -> String {
    if entry.hard == 0.0 && entry.inode_hard == 0.0 {
        return String::new();
    }
    let text = amounts_text(entry.hard, entry.inode_hard, language);
    if dated && !entry.is_enforced() {
        format!("{text} ({})", starts_text(entry, language))
    } else {
        text
    }
}

/// A place as a part of the row; `at_limit` says what its hard limit does once reached.
fn part(name: String, holder: &Holder, entry: &Entry, at_limit: &str, language: Language) -> Part {
    let mut used = amounts_text(entry.used, entry.inodes, language);
    let Some(worst) = entry.past().first().copied() else {
        return Part::new(name, used, limit(entry, true, language), State::Ok);
    };
    let row = Past {
        holder,
        entry,
        worst,
        owner: None,
    };
    if !row.is_at_hard() {
        let state = row.describe(language).state;
        return Part::new(name, used, limit(entry, true, language), State::Warn).when(state);
    }
    let over = row.overage(language);
    if !over.is_empty() {
        used = say(language, "{used} ({over} 초과)")
            .replace("{used}", &used)
            .replace("{over}", &over);
    }
    if !entry.is_enforced() {
        // Announced: told now, refused and held from its moment.
        let when = format!("{} {at_limit}", starts_text(entry, language));
        return Part::new(name, used, limit(entry, false, language), State::Warn).when(when);
    }
    Part::new(name, used, limit(entry, true, language), State::Act).when(at_limit)
}

/// A tree with one limit: the kernel refuses the write, and no hold follows. The parts of it
/// that are the person's are named with their number and size.
fn project(holder: &Holder, entry: &Entry, mine: &[&Share], language: Language) -> Part {
    let mut name = say(language, "{where} 프로젝트 {project}")
        .replace("{where}", &holder.place.name(entry.shared))
        .replace("{project}", &holder.name);
    if !mine.is_empty() {
        let total = mine.iter().fold(0.0, |total, part| total + part.bytes);
        name += &say(language, " (내 폴더 {folders}개 {size})")
            .replace("{folders}", &mine.len().to_string())
            .replace("{size}", &size(total));
    }
    part(name, holder, entry, say(language, REFUSED), language)
}

fn in_order<'r>(
    mut found: Vec<(&'r Holder, &'r Entry)>,
    site: &Site,
) -> Vec<(&'r Holder, &'r Entry)> {
    found.sort_by_cached_key(|(holder, _)| holder.order(site));
    found
}

pub fn measure(asked: &Asked<'_>) -> Result<Row, Unmeasured> {
    let (language, user) = (asked.language, asked.user);
    let Some(rule) = asked.part("disk") else {
        return Ok(Row::off(language, RULE));
    };
    let Some(prometheus) = asked.prometheus else {
        let why = Unread::NoPrometheus.why();
        return Ok(Row::unknown(language, RULE, why));
    };
    let report = Report::collect(prometheus, asked.now, false, asked.site)?.unwrap_or_default();
    // A filesystem only counted limits nobody.
    let own = report.users.iter();
    let own = own.filter(|(holder, entry)| holder.name == user && entry.is_limited());
    let answers = |holder: &Holder| {
        let mut owners = report.owners.get(holder).into_iter().flatten();
        owners.any(|owner| owner == user) || !parts_of(&report, holder, user).is_empty()
    };
    let projects = report.projects.iter().filter(|(holder, _)| answers(holder));
    let at_limit = consequences(rule.get("holds_on").truthy(), language);
    let mut parts = Vec::new();
    for (holder, entry) in in_order(own.collect(), asked.site) {
        let name = holder.place.name(entry.shared);
        parts.push(part(name, holder, entry, &at_limit, language));
    }
    for (holder, entry) in in_order(projects.collect(), asked.site) {
        let mine = parts_of(&report, holder, user);
        parts.push(project(holder, entry, &mine, language));
    }
    if parts.is_empty() {
        let none = say(language, "한도 적용 파일시스템 없음");
        return Ok(Row::new(language, RULE, none, "", State::Ok));
    }
    Ok(Row::places(language, RULE, parts))
}
