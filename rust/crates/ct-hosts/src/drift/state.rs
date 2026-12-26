//! What a run remembers for the next, and the whole list for whoever asks.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use ct_sys::exits::Failure;
use ct_sys::kept::{self, Reader};
use ct_sys::{files, time};
use ct_text::Json;
use ct_text::json::{Style, dumps, object};
use ct_text::number::truncate;

use super::config::Allowance;
use super::{Collected, Items, Kind, NAME, Sifted};
use crate::audit::shown;

/// When each item was first seen, in seconds since 1970; 0 for one of the standing list.
pub(super) type Times = BTreeMap<String, i64>;

/// What the last run left.
#[derive(Debug, Clone, Default)]
pub(super) struct State {
    pub(super) full: Option<f64>,
    /// The slow kind as it was read, None where it was not.
    pub(super) slow: Option<Vec<PathBuf>>,
    /// By kind; None where the run kept no times.
    pub(super) first: Option<BTreeMap<String, Times>>,
    pub(super) claims: Vec<String>,
}

fn texts(value: &Json) -> Vec<String> {
    let texts = value.items().iter().filter_map(Json::as_str);
    texts.map(str::to_owned).collect()
}

fn times(value: &Json) -> Option<Times> {
    let whole = |value: &Json| value.as_int().or_else(|| value.as_float().map(truncate));
    let items = value.as_map()?.iter();
    Some(
        items
            .filter_map(|(item, at)| Some((item.to_owned(), whole(at)?)))
            .collect(),
    )
}

fn first(state: &Json) -> Option<BTreeMap<String, Times>> {
    let kinds = state.get("first").as_map()?.iter();
    Some(
        kinds
            .filter_map(|(kind, items)| Some((kind.to_owned(), times(items)?)))
            .collect(),
    )
}

impl State {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let then = "everything found is new";
        let state = kept::read(Path::new(path), NAME, then, Reader::Holding)?;
        let state = Json::Map(state.unwrap_or_default());
        let slow = state.get("slow").find("changed_conffiles").map(texts);
        Ok(State {
            full: state.get("full").as_float(),
            slow: slow.map(|paths| paths.into_iter().map(PathBuf::from).collect()),
            first: first(&state),
            claims: texts(state.get("claims")),
        })
    }
}

pub(super) fn save(
    path: &str,
    now: i64,
    collected: &Collected,
    first: &BTreeMap<Kind, Times>,
    sifted: &Sifted<'_>,
) -> Result<(), Failure> {
    let items = |items: &Items| {
        let kinds = items
            .iter()
            .map(|(kind, items)| (kind.name(), items.clone().into()));
        Json::Map(kinds.collect())
    };
    let seen = first.iter().map(|(kind, times)| {
        let times = times
            .iter()
            .map(|(item, at)| (item.as_str(), Json::from(*at)));
        (kind.name(), Json::Map(times.collect()))
    });
    let entries =
        |own: &[&Allowance]| Json::List(own.iter().map(|own| own.entry.clone()).collect());
    let slow: Vec<String> = collected.slow.iter().map(|path| shown(path)).collect();
    let state = object([
        ("at", now.into()),
        ("full", collected.full.into()),
        ("kinds", items(&collected.found)),
        ("slow", object([("changed_conffiles", slow.into())])),
        ("first", Json::Map(seen.collect())),
        ("claims", collected.claims.clone().into()),
        ("left", items(&sifted.left)),
        ("accepted", items(&sifted.accepted)),
        ("unused", entries(&sifted.unused)),
        ("expired", entries(&sifted.expired)),
    ]);
    let style = Style {
        indent: Some(1),
        sort_keys: true,
        ..Style::default()
    };
    let path = Path::new(path);
    if let Some(directory) = path.parent() {
        // This may be the first tool on a host that keeps a state.
        fs::create_dir_all(directory).map_err(|error| {
            let missing = directory.ancestors().take_while(|above| !above.exists());
            Failure::file(missing.last().unwrap_or(directory), error)
        })?;
    }
    files::write_atomic(path, &(dumps(&state, style) + "\n"), 0o600)
}

/// The last run's whole list, by kind.
pub(super) fn show(path: &str) -> Result<String, Failure> {
    let state = kept::read(Path::new(path), NAME, "nothing to show", Reader::Passing)?;
    let state = state.unwrap_or_default();
    if state.is_empty() {
        let said = format!("{path}: no run yet (systemctl start host-drift)");
        return Err(Failure::CannotRun(said));
    }
    let state = Json::Map(state);
    let minute = |at: i64| time::minute(time::local(at));
    let at = state.get("at").as_float().map(truncate).unwrap_or_default();
    let mut out = vec![format!("host-drift, {}", minute(at))];
    let first = first(&state).unwrap_or_default();
    for kind in Kind::ALL {
        for item in texts(state.get("left").get(kind.name())) {
            let when = first
                .get(kind.name())
                .and_then(|times| times.get(&item))
                .copied();
            let since = when.filter(|when| *when != 0);
            let since = since.map(|when| format!("\tsince {}", minute(when)));
            out.push(format!(
                "{}\t{item}{}",
                kind.name(),
                since.unwrap_or_default()
            ));
        }
    }
    let said = |value: &Json| match value {
        Json::Str(text) => text.clone(),
        value => value.repr(),
    };
    for entry in state.get("unused").items() {
        let (item, reason) = (said(entry.get("item")), said(entry.get("reason")));
        out.push(format!("allowance_unused\t{item} ({reason})"));
    }
    for entry in state.get("expired").items() {
        let of = |key| said(entry.get(key));
        let why = format!("(until {}, {})", of("until"), of("reason"));
        out.push(format!("allowance_expired\t{} {why}", of("item")));
    }
    Ok(out.join("\n") + "\n")
}
