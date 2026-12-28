//! A person's temporary larger disk limit, asked for and given by rule.
//!
//! Each round, in this order: an increase whose end has come ends; one that will have run its
//! longest when the notice has passed is told its end; where the file system is full, once a
//! day, those past their guaranteed days who use more than their own limit are told their end,
//! the lowest in priority first and only as many as it takes; then the waiting are looked at in
//! order of priority, never past the first who cannot start. Priority: the fewest days of
//! increase in the last year first, then who asked first. A request is never refused for want
//! of room: it waits.
//!
//! What a person must be told is kept in the document until the bot says it told them.

mod document;

use std::path::Path;

use ct_state::{OnFailure, Store};
use ct_text::json::Map;
use ct_text::text::repr;
use ct_text::{Json, number};

pub use document::{Disk, Document, Held};

use crate::bot_serve;
use crate::fault::Error;

/// The site's rule.
#[derive(Debug, Clone, PartialEq)]
pub struct Rule {
    /// Times a person's own limit, as an administrator's exception is written.
    pub factor: f64,
    /// How many people hold an increase at once.
    pub places: usize,
    /// Nobody is asked to give theirs back before so many days.
    pub guaranteed_days: i64,
    pub max_days: i64,
    /// An increase ends so many days after its person is told.
    pub notice_days: i64,
    /// The share of the file system the increases may take it to.
    pub fill: f64,
    /// As the config has it, for the bot.
    shown: Json,
}

/// Where increases are given, and by what rule.
#[derive(Debug, Clone, PartialEq)]
pub struct Settings {
    pub filesystem: String,
    /// The document of who holds one and who waits.
    pub state: String,
    pub rule: Rule,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    Text,
    Table,
    Whole,
    Number,
}

const SETTINGS: &[(&str, Kind)] = &[
    ("filesystem", Kind::Text),
    ("state", Kind::Text),
    ("rule", Kind::Table),
];
const RULE: &[(&str, Kind)] = &[
    ("factor", Kind::Number),
    ("places", Kind::Whole),
    ("guaranteed_days", Kind::Whole),
    ("max_days", Kind::Whole),
    ("notice_days", Kind::Whole),
    ("fill", Kind::Number),
];

impl Settings {
    /// The settings of a config's `increase`, refused where a round could not run by them.
    /// `limited` are the file systems that have limits.
    pub fn read<'a>(
        settings: &Map,
        mut limited: impl Iterator<Item = &'a String>,
        place: &str,
    ) -> Result<Self, Error> {
        checked(settings, SETTINGS, place)?;
        let table = settings.get("rule").cloned().unwrap_or_default();
        if let Some(rule) = table.as_map() {
            checked(rule, RULE, place)?;
        }
        let text = |key| settings.get(key).unwrap_or(&Json::Null).text().to_owned();
        let filesystem = text("filesystem");
        if !limited.any(|limited| *limited == filesystem) {
            return Err(Error::Refused(format!(
                "{place}: increase: {filesystem} has no limits to raise"
            )));
        }
        let whole = |key| table.get(key).as_int().unwrap_or(0);
        let rule = Rule {
            factor: table.get("factor").as_float().unwrap_or(0.0),
            places: usize::try_from(whole("places")).unwrap_or(0),
            guaranteed_days: whole("guaranteed_days"),
            max_days: whole("max_days"),
            notice_days: whole("notice_days"),
            fill: table.get("fill").as_float().unwrap_or(0.0),
            shown: table,
        };
        let days = 0 < rule.notice_days
            && rule.notice_days < rule.guaranteed_days
            && rule.guaranteed_days < rule.max_days;
        if !(0.0 < rule.fill && rule.fill <= 1.0 && rule.factor > 1.0 && rule.places > 0 && days) {
            return Err(Error::Refused(format!(
                "{place}: increase: needs factor > 1, 0 < fill <= 1 and notice_days < guaranteed_days < max_days"
            )));
        }
        Ok(Settings {
            filesystem,
            state: text("state"),
            rule,
        })
    }
}

fn checked(part: &Map, keys: &[(&str, Kind)], place: &str) -> Result<(), Error> {
    for &(key, kind) in keys {
        let fits = part.get(key).is_some_and(|value| match kind {
            Kind::Text => matches!(value, Json::Str(_)),
            Kind::Table => matches!(value, Json::Map(_)),
            Kind::Whole => matches!(value, Json::Int(_)),
            Kind::Number => matches!(value, Json::Int(_) | Json::Float(_)),
        });
        if !fits {
            return Err(Error::Refused(format!(
                "{place}: increase: {key} is missing or of the wrong type"
            )));
        }
    }
    let known = |key: &str| keys.iter().any(|(known, _)| *known == key);
    let mut unknown: Vec<&str> = part.keys().filter(|key| !known(key)).collect();
    if unknown.is_empty() {
        return Ok(());
    }
    unknown.sort_unstable();
    Err(Error::Refused(format!(
        "{place}: increase: {}: not a setting",
        unknown.join(", ")
    )))
}

/// Changes the document of the settings under its lock and runs a round. `disk` reads what the
/// file system has, once the document is held and before `act` changes it.
pub(crate) fn change<T>(
    settings: &Settings,
    now: f64,
    act: impl FnOnce(&mut Document, &Disk) -> Result<(), Error>,
    disk: impl FnOnce() -> Result<Disk, Error>,
    say: impl FnOnce(&Document, &Disk) -> T,
) -> Result<T, Error> {
    let path = Path::new(&settings.state);
    Store::in_files().change(path, 0o600, "disk-quota", OnFailure::Forget, |map| {
        let kept = Json::Map(std::mem::take(map));
        let mut document = if kept.truthy() {
            Document::read(&kept)?
        } else {
            Document::default()
        };
        if let Json::Map(kept) = kept {
            *map = kept;
        }
        let disk = disk()?;
        act(&mut document, &disk)?;
        document.advance(now, &settings.rule, &disk);
        document.write(map);
        Ok(say(&document, &disk))
    })
}

/// The bot's requests, with how many arguments each takes.
const ARITY: &[(&str, std::ops::RangeInclusive<usize>)] = &[
    ("list", 0..=0),
    ("ask", 2..=2),
    ("back", 1..=1),
    ("told", 1..=100),
];

/// The answer to the bot's request; a round follows every one, so an asker learns at once
/// whether theirs started.
pub(crate) fn serve(
    settings: &Settings,
    original: Option<&str>,
    now: f64,
    disk: impl FnOnce() -> Result<Disk, Error>,
) -> Result<Json, Error> {
    let words = bot_serve::request(original, ARITY)?;
    let second = number::truncate(now);
    let act = |document: &mut Document, disk: &Disk| match words.as_slice() {
        [ask, user, reason] if ask == "ask" => document.ask(user, reason, second, disk),
        [back, user] if back == "back" => document.give_back(user, second),
        [told, ids @ ..] if told == "told" => {
            let ids = ids.iter().map(|id| {
                number::parse_int(id).ok_or_else(|| {
                    Error::Broken(format!(
                        "invalid literal for int() with base 10: {}",
                        repr(id)
                    ))
                })
            });
            let ids: Vec<i64> = ids.collect::<Result<_, _>>()?;
            document.told(&ids);
            Ok(())
        }
        _ => Ok(()),
    };
    change(settings, now, act, disk, |document, disk| {
        document.listing(now, &settings.rule, disk)
    })
}
