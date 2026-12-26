//! What the runs keep between them: a file of each run beside the hourly one's, so that runs on
//! different timers never race over one. A missing or damaged one, or a damaged entry, is a fresh
//! start for what it held.

use std::fs;
use std::path::PathBuf;

use ct_notify::notices::told_at;
use ct_sys::exits::Failure;
use ct_sys::files::write_atomic;
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};

use super::idle::is_begun;
use super::{Reports, stored};

/// A file of state, and what it held.
pub(super) struct Kept {
    path: PathBuf,
    pub state: Map,
}

fn read(path: &PathBuf) -> Map {
    // BUG(port): one that is there and cannot be read (no permission, a disk's error) is a fresh start
    // too, without a word, and the save at the end writes over what it held.
    let text = fs::read_to_string(path).unwrap_or_default();
    match json::parse(&text) {
        Ok(Json::Map(state)) => state,
        _ => Map::new(),
    }
}

/// The entries of a map that hold for a test; none of what is no map.
fn entries(state: &Map, key: &str, whole: impl Fn(&Map, &str, &Json) -> bool) -> Json {
    let given = state.get(key).and_then(Json::as_map);
    let mut kept = Map::new();
    if let Some(given) = given {
        for (name, value) in given
            .iter()
            .filter(|(name, value)| whole(given, name, value))
        {
            kept.insert(name, value.clone());
        }
    }
    Json::Map(kept)
}

fn is_number(value: &Json) -> bool {
    value.as_float().is_some() && !matches!(value, Json::Bool(_))
}

/// A day message's record: its date, and what [`ct_notify::slack::Slack::keep`] knows of it.
fn is_day(day: &Json) -> bool {
    let kept = day.find("kept");
    day.get("date").as_str().is_some()
        && kept.is_none_or(|kept| matches!(kept, Json::Map(_) | Json::Null))
}

impl Kept {
    /// The state of a run of its own: only what are maps in it.
    pub(super) fn beside(reports: &Reports<'_>, name: &str) -> Self {
        let path = reports.config.state_file.with_file_name(name);
        let mut state = read(&path);
        state.retain(|_, value| matches!(value, Json::Map(_)));
        Kept { path, state }
    }

    /// The hourly run's: `idle`, when each job turned idle; `users`, the member IDs looked up;
    /// `day` and `site_day`, the day messages'; `site_past`, the samples of days whose summary
    /// lacked a server; `idle_cancels`, the cancels begun and not told yet; `io_recorded`, those of
    /// other rules an hour's record named.
    pub(super) fn hourly(reports: &Reports<'_>) -> Self {
        let path = reports.config.state_file.clone();
        let state = read(&path);
        let get = |key: &str| state.get(key).unwrap_or(&Json::Null);
        let of = |day: &Json, samples: Json| {
            object([
                ("date", day.get("date").clone()),
                ("samples", samples),
                ("kept", day.get("kept").clone()),
            ])
        };
        let (day, site_day) = (get("day"), get("site_day"));
        let list = |samples: &Json| matches!(samples, Json::List(_));
        let empty = || object([]);
        let samples = day.get("samples");
        let own = Map::from_iter([
            (
                "day",
                if is_day(day) && list(samples) {
                    of(day, samples.clone())
                } else {
                    empty()
                },
            ),
            (
                "site_day",
                if is_day(site_day) {
                    let samples = site_day.get("samples");
                    let samples = Some(samples).filter(|samples| list(samples));
                    of(site_day, samples.cloned().unwrap_or(Json::List(Vec::new())))
                } else {
                    empty()
                },
            ),
            (
                "site_past",
                entries(&state, "site_past", |_, _, value| list(value)),
            ),
            (
                "idle_cancels",
                entries(&state, "idle_cancels", |_, _, value| is_begun(value)),
            ),
            (
                "io_recorded",
                entries(&state, "io_recorded", |given, key, _| {
                    told_at(given, key).is_some()
                }),
            ),
            (
                "idle",
                entries(&state, "idle", |_, _, value| is_number(value.get("since"))),
            ),
            (
                "users",
                entries(&state, "users", |_, _, value| {
                    value.get("checked").as_float().is_some() && value.get("id").as_str().is_some()
                }),
            ),
        ]);
        Kept { path, state: own }
    }

    /// A copy of a map of the state, for its caller to change and [`Kept::put`] back. The state
    /// keeps its own until then: a step that ends early changes nothing of it, and the save that
    /// comes whatever fails writes what was there.
    pub(super) fn map(&self, key: &str) -> Map {
        let map = self.state.get(key).and_then(Json::as_map);
        map.cloned().unwrap_or_default()
    }

    pub(super) fn put(&mut self, key: &str, map: Map) {
        self.state.insert(key.to_owned(), Json::Map(map));
    }

    pub(super) fn save(&self) -> Result<(), Failure> {
        let state = dumps(&Json::Map(self.state.clone()), Style::default());
        write_atomic(&self.path, &state, 0o600)
    }

    /// Writes these alone, in this order.
    pub(super) fn save_as<const N: usize>(&self, state: [(&str, Json); N]) -> Result<(), Failure> {
        write_atomic(&self.path, &dumps(&object(state), Style::default()), 0o600)
    }
}

/// A day message as the state has it.
#[derive(Debug, Clone, Default)]
pub(super) struct Day {
    pub date: String,
    pub samples: Vec<Json>,
    /// What [`Slack::keep`] knows of it, null for nothing yet.
    pub kept: Json,
}

impl Day {
    pub(super) fn of(kept: &Kept, key: &str) -> Self {
        let day = Json::Map(kept.map(key));
        Day {
            date: day.get("date").text().to_owned(),
            samples: day.get("samples").items().to_vec(),
            kept: day.get("kept").clone(),
        }
    }

    pub(super) fn put(self, kept: &mut Kept, key: &str) {
        if self.date.is_empty() {
            return kept.put(key, Map::new());
        }
        kept.put(
            key,
            Map::from_iter([
                ("date", self.date.into()),
                ("samples", Json::List(self.samples)),
                ("kept", self.kept),
            ]),
        );
    }

    pub(super) fn record(&self) -> Option<ct_notify::slack::Record> {
        stored(&self.kept)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_a_step_was_given_and_did_not_put_back_is_still_saved() {
        let place = std::env::temp_dir().join(format!("ct-reports-kept-{}", std::process::id()));
        let state = r#"{"day": {"date": "2026-12-26"}, "users": {"ann": {"id": "UANN"}}}"#;
        let Ok(Json::Map(whole)) = json::parse(state) else {
            panic!("no state")
        };
        let mut kept = Kept {
            path: place.clone(),
            state: whole,
        };
        let mut users = kept.map("users");
        users.remove("ann");
        kept.save().unwrap();
        assert_eq!(fs::read_to_string(&place).unwrap(), state);
        kept.put("users", users);
        kept.save().unwrap();
        let put = r#"{"day": {"date": "2026-12-26"}, "users": {}}"#;
        assert_eq!(fs::read_to_string(&place).unwrap(), put);
        fs::remove_file(&place).unwrap();
    }
}
