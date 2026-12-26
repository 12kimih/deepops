//! The site's storage status in Slack: each server's every mount, how full, and who holds what.

use std::collections::BTreeSet;

use ct_notify::cards::{self, BadLabel, Column, Report};
use ct_notify::slack::text::bar;
use ct_site::Site;
use ct_sys::time;
use ct_term::measure::size;
use ct_text::Json;
use ct_text::number::truncate;
use indexmap::IndexMap;

use super::{Disk, People, Source, fullest, own, shared_note, silent};

/// What stands in the place of a source that did not answer, and of one that did and holds nothing
/// for that time (it was off).
pub const NO_ANSWER: &str = "No answer. Its figures follow once it is back.";
pub const NO_FIGURES: &str = "No figures for this time.";
/// The people of each mount's own the card names beside those who hold the most in all.
const OF_EACH_MOUNT: usize = 3;
const COLUMNS: [&str; 5] = ["mount", "kind", "used", "size", "full"];
/// How wide a gauge is.
const BAR: usize = 10;

/// A message of the status channel.
#[derive(Debug, Clone)]
pub struct Card {
    /// The notification.
    pub text: String,
    pub blocks: Vec<Json>,
    /// Its thread: the title and the blocks of each.
    pub thread: Vec<(String, Vec<Json>)>,
}

/// One server's mounts, each with its disk's kind and its use.
fn mounts_table(disks: &[&Disk]) -> String {
    let rows = disks.iter().map(|disk| {
        let full = (disk.size != 0.0).then_some(100.0 * disk.used / disk.size);
        vec![
            disk.mount.clone(),
            disk.kind.to_owned(),
            size(disk.used),
            size(disk.size),
            bar(full, BAR),
        ]
    });
    cards::grid(&COLUMNS.map(Column::Of), &rows.collect::<Vec<_>>())
}

/// One server's people by what they hold on each of its mounts and in all, the largest first: a
/// row a person and a column a mount, so one table says who fills which disk. With `top`, so many
/// people and the first few of every mount. "" for nobody.
fn people_table(disks: &[&Disk], people: &People, top: Option<usize>) -> String {
    let of = |disk: &Disk| people.get(&(disk.source.clone(), disk.mount.clone()));
    let mut held: IndexMap<&str, IndexMap<&str, f64>> = IndexMap::new();
    let mut first = BTreeSet::new();
    for disk in disks {
        for (at, (user, used)) in of(disk).into_iter().flatten().enumerate() {
            held.entry(user).or_default().insert(&disk.mount, *used);
            if at < OF_EACH_MOUNT {
                first.insert(user.as_str());
            }
        }
    }
    let mut ranked: Vec<(&str, f64, &IndexMap<&str, f64>)> = held
        .iter()
        .map(|(user, each)| (*user, each.values().fold(0.0, |all, used| all + used), each))
        .collect();
    ranked.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(b.0)));
    let rows: Vec<Vec<String>> = ranked
        .into_iter()
        .enumerate()
        .filter(|(at, (user, ..))| top.is_none_or(|top| *at < top) || first.contains(user))
        .map(|(_, (user, all, each))| {
            let on = disks.iter().map(|disk| {
                let used = each.get(disk.mount.as_str());
                used.map_or_else(|| "-".to_owned(), |used| size(*used))
            });
            [user.to_owned(), size(all)].into_iter().chain(on).collect()
        })
        .collect();
    if rows.is_empty() {
        return String::new();
    }
    let mounts = disks.iter().map(|disk| Column::Named(&disk.mount));
    let columns = [Column::Of("user"), Column::Of("total")].into_iter();
    cards::grid(&columns.chain(mounts).collect::<Vec<_>>(), &rows)
}

/// The storage status of a time: a part for each of the site's own sources, in their order, with
/// its every mount and its largest users; in the thread each server's every person. A server
/// without disks has its part too, which says why. Refused where a server's name breaks the rule of
/// titles.
pub fn disk_message(
    now: f64,
    site: &Site,
    sources: &[Source],
    disks: &[Disk],
    people: &People,
    failures: &[String],
) -> Result<Card, BadLabel> {
    let stamp = time::day(time::local(truncate(now)));
    let quiet = silent(failures);
    let top = usize::try_from(cards::top(site)).ok();
    let mut said = Vec::new();
    let mut thread = Vec::new();
    let mut blocks = vec![cards::status(Report::Disk, &stamp)];
    for Source { name, .. } in own(sources) {
        let mine: Vec<&Disk> = disks.iter().filter(|disk| disk.source == *name).collect();
        said.push(format!("{name} {}", fullest(mine.iter().copied())));
        if mine.is_empty() {
            let silent = quiet.contains(&name.as_str());
            let why = if silent { NO_ANSWER } else { NO_FIGURES };
            blocks.extend(cards::part(name, &[why])?);
            continue;
        }
        let first = people_table(&mine, people, top);
        let first = if first.is_empty() {
            first
        } else {
            cards::sub(&cards::titled("top", ""), &first)?
        };
        blocks.extend(cards::part(name, &[mounts_table(&mine), first])?);
        let everyone = people_table(&mine, people, None);
        if !everyone.is_empty() {
            let part = cards::part(&cards::titled("per_user", name), &[everyone])?;
            thread.push((format!("{name} {stamp}"), part));
        }
    }
    let below = if thread.is_empty() {
        stamp.clone()
    } else {
        format!("{} in the thread.", cards::titled("per_user", ""))
    };
    let mut notes = vec![below, shared_note(sources, disks, people)];
    notes.retain(|note| !note.is_empty());
    blocks.push(cards::note(&notes.join("\n")));
    let said = if said.is_empty() {
        "no figures".to_owned()
    } else {
        said.join(", ")
    };
    Ok(Card {
        text: format!("{} {stamp}: {said}", Report::Disk.title()),
        blocks,
        thread,
    })
}
