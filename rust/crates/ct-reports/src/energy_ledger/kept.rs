//! A day as the ledger keeps it, read back for a report.

use std::path::Path;

use ct_sys::exits::Failure;
use ct_sys::kept::read_whole;
use ct_text::Json;
use indexmap::IndexMap;

use crate::strict::{Entry, Wrong};

/// A run's row.
#[derive(Debug, Clone, Default)]
pub struct Job {
    /// Its label and its start: which run it is.
    pub run: (String, i64),
    pub user: String,
    pub account: String,
    pub maintenance: bool,
    pub allocated: f64,
    pub measured: f64,
    pub rated: f64,
    /// Whether its nodes were measured the whole time.
    pub complete: bool,
    /// Its rated energy for the minutes they were not; None in a day computed before they were
    /// kept apart.
    pub unmeasured_rated: Option<f64>,
}

impl Job {
    /// What it is charged by its ratings: the minutes its nodes were not measured, or all of it
    /// where the day does not keep them apart.
    pub fn by_rating(&self) -> f64 {
        if self.complete {
            0.0
        } else {
            self.unmeasured_rated.unwrap_or(self.rated)
        }
    }

    /// Its own energy in the report: its allocated figure, and its rated one for the minutes its
    /// nodes were not measured. Nothing for them would let whoever ran while the monitoring was
    /// away go free.
    pub fn charged(&self) -> f64 {
        if self.unmeasured_rated.is_some() || self.complete {
            self.allocated + self.by_rating()
        } else {
            self.by_rating()
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct Node {
    pub partition: String,
    pub idle_allocated: f64,
    pub idle_measured: f64,
    pub wall: f64,
    /// The minutes its wall power is not known.
    pub missing: i64,
}

/// A run without an end in accounting whose job the controller did not know.
#[derive(Debug, Clone)]
pub struct Unknown {
    pub run: (String, i64),
    pub seconds: i64,
}

#[derive(Debug, Clone, Default)]
pub struct Day {
    pub end: i64,
    /// What it lacks, a line on each host: the wall power and what the measured figure alone
    /// needs.
    pub lacks: Vec<String>,
    pub nodes: IndexMap<String, Node>,
    /// The wall energy of each shared host.
    pub shared: IndexMap<String, f64>,
    pub jobs: Vec<Job>,
    /// Each person's lab that day; empty where the site groups by account.
    pub groups: IndexMap<String, String>,
    pub labs_active: Vec<String>,
    /// None in a day computed before they were looked for.
    pub unknown: Option<Vec<Unknown>>,
    /// When it was computed; 0 where it does not say.
    pub computed: f64,
}

/// A run: its label and its start.
fn run_of(row: &Entry<'_>) -> Result<(String, i64), Wrong> {
    Ok((row.text("job_id")?.to_owned(), row.whole("start")?))
}

fn job(row: Entry<'_>) -> Result<Job, Wrong> {
    let run = run_of(&row)?;
    let row = row.named(&format!("run {}", run.0));
    let (complete, apart) = ("allocated_complete", "unmeasured_rated_kwh");
    Ok(Job {
        run,
        user: row.text("user")?.to_owned(),
        account: row.text("account")?.to_owned(),
        maintenance: row.flag("maintenance")?,
        allocated: row.amount("allocated_kwh")?,
        measured: row.amount("measured_kwh")?,
        rated: row.amount("rated_kwh")?,
        complete: !row.has(complete) || row.flag(complete)?,
        unmeasured_rated: row.has(apart).then(|| row.amount(apart)).transpose()?,
    })
}

fn node(row: &Entry<'_>) -> Result<Node, Wrong> {
    Ok(Node {
        partition: row.text("partition")?.to_owned(),
        idle_allocated: row.amount("idle_allocated_kwh")?,
        idle_measured: row.amount("idle_measured_kwh")?,
        wall: row.amount("wall_kwh")?,
        missing: row.whole("wall_missing_minutes")?,
    })
}

impl Day {
    /// A kept day; `file` is where it is kept. What it holds of a wrong kind, or lacks, is refused:
    /// what an older computation did not write yet is None or nothing.
    pub fn of(kept: &Json, file: &Path) -> Result<Self, Wrong> {
        let day = Entry::new(kept, file.display().to_string())?;
        let texts = |key: &str| {
            if day.has(key) {
                day.texts(key)
            } else {
                Ok(Vec::new())
            }
        };
        let mut lacks = day.texts("incomplete")?;
        lacks.extend(texts("measured_incomplete")?);
        let nodes = day.row("nodes")?.each()?.into_iter();
        let shared = day.row("shared")?.each()?.into_iter();
        let groups = if day.has("groups") {
            day.row("groups")?.each_text()?
        } else {
            Vec::new()
        };
        let unknown = |row: Entry<'_>| {
            Ok(Unknown {
                run: run_of(&row)?,
                seconds: row.whole("seconds")?,
            })
        };
        let unknown = if day.has("unknown_runs") {
            let rows = day.rows("unknown_runs")?.into_iter();
            Some(rows.map(unknown).collect::<Result<_, _>>()?)
        } else {
            None
        };
        Ok(Day {
            end: day.whole("end")?,
            lacks,
            nodes: nodes
                .map(|(name, row)| Ok((name, node(&row)?)))
                .collect::<Result<_, _>>()?,
            shared: shared
                .map(|(name, row)| Ok((name, row.amount("wall_kwh")?)))
                .collect::<Result<_, _>>()?,
            jobs: day
                .rows("jobs")?
                .into_iter()
                .map(job)
                .collect::<Result<_, _>>()?,
            groups: groups.into_iter().collect(),
            labs_active: texts("labs_active")?,
            unknown,
            computed: if day.has("computed") {
                day.amount("computed")?
            } else {
                0.0
            },
        })
    }
}

/// The file of a day as it stands; None where there is none. One that is there and cannot be read or
/// is damaged is a failure: computed over, it would lose whose labs were charged.
pub(super) fn read(path: &Path) -> Result<Option<Json>, Failure> {
    Ok(read_whole(path)?.map(Json::Map))
}

#[cfg(test)]
pub(super) mod tests {
    use super::*;
    use ct_text::json::{Map, dumps, parse};

    pub(in super::super) const WHOLE: &str = r#"{"start": 0, "end": 86400, "incomplete": [], "measured_incomplete": [],
        "nodes": {"g1": {"partition": "gpu", "idle_allocated_kwh": 1, "idle_measured_kwh": 0.5, "wall_kwh": 9.5, "wall_missing_minutes": 0}},
        "shared": {"login": {"wall_kwh": 2.5}}, "groups": {"alice": "lab-a"}, "labs_active": ["lab-a"], "computed": 90000,
        "jobs": [{"job_id": "7_1", "start": 60, "user": "alice", "account": "a", "maintenance": false, "allocated_complete": true,
            "allocated_kwh": 5.5, "measured_kwh": 5, "rated_kwh": 7, "unmeasured_rated_kwh": 1}],
        "unknown_runs": [{"job_id": "7_1", "start": 60, "seconds": 9}]}"#;

    /// The value with the one at a path replaced, or taken out.
    fn with(value: &Json, path: &[&str], new: Option<&Json>) -> Json {
        let (key, rest) = path.split_first().unwrap();
        let changed = |old: &Json| {
            if rest.is_empty() {
                new.cloned()
            } else {
                Some(with(old, rest, new))
            }
        };
        match value {
            Json::List(items) => {
                let mut items = items.clone();
                items[0] = changed(&items[0]).unwrap();
                Json::List(items)
            }
            Json::Map(map) => {
                let pairs = map.iter().filter_map(|(name, old)| {
                    let mine = *name == **key;
                    Some((
                        name.to_string(),
                        if mine { changed(old)? } else { old.clone() },
                    ))
                });
                let mut out = Map::new();
                for (name, value) in pairs {
                    out.insert(name, value);
                }
                Json::Map(out)
            }
            other => panic!("{} holds nothing", other.repr()),
        }
    }

    #[test]
    fn what_is_not_of_its_kind_is_refused_by_its_name() {
        const FIGURES: &[&str] = &[
            "null", "true", r#""5""#, "[5]", "{}", "-1", "NaN", "Infinity",
        ];
        const WHOLES: &[&str] = &["null", "true", r#""5""#, "5.5", "[]"];
        const TEXTS: &[&str] = &["null", "5", "true", "[]", "{}"];
        const OTHERS: &[&str] = &["null", "5", r#""x""#, "true"];
        let whole = parse(WHOLE).unwrap();
        let of = |kept: &Json| Day::of(kept, Path::new("d.json"));
        assert_eq!(of(&whole).unwrap().jobs.len(), 1);
        // A key, what it must not hold, and whether a day without it is an older one.
        let all: &[(&[&str], &[&str], bool)] = &[
            (&["jobs", "0", "allocated_kwh"], FIGURES, false),
            (&["jobs", "0", "measured_kwh"], FIGURES, false),
            (&["jobs", "0", "rated_kwh"], FIGURES, false),
            (&["jobs", "0", "unmeasured_rated_kwh"], FIGURES, true),
            (&["nodes", "g1", "idle_allocated_kwh"], FIGURES, false),
            (&["nodes", "g1", "idle_measured_kwh"], FIGURES, false),
            (&["nodes", "g1", "wall_kwh"], FIGURES, false),
            (&["shared", "login", "wall_kwh"], FIGURES, false),
            (&["computed"], FIGURES, true),
            (&["end"], WHOLES, false),
            (&["nodes", "g1", "wall_missing_minutes"], WHOLES, false),
            (&["jobs", "0", "start"], WHOLES, false),
            (&["unknown_runs", "0", "start"], WHOLES, false),
            (&["unknown_runs", "0", "seconds"], WHOLES, false),
            (&["jobs", "0", "job_id"], TEXTS, false),
            (&["jobs", "0", "user"], TEXTS, false),
            (&["jobs", "0", "account"], TEXTS, false),
            (&["nodes", "g1", "partition"], TEXTS, false),
            (&["unknown_runs", "0", "job_id"], TEXTS, false),
            (&["groups", "alice"], TEXTS, true),
            (
                &["jobs", "0", "maintenance"],
                &["null", "0", r#""no""#],
                false,
            ),
            (
                &["jobs", "0", "allocated_complete"],
                &["null", "0", r#""no""#],
                true,
            ),
            (&["jobs"], OTHERS, false),
            (&["nodes"], OTHERS, false),
            (&["shared"], OTHERS, false),
            (&["incomplete"], OTHERS, false),
            (&["measured_incomplete"], OTHERS, true),
            (&["labs_active"], OTHERS, true),
            (&["groups"], OTHERS, true),
            (&["unknown_runs"], OTHERS, true),
            (&["labs_active", "0"], TEXTS, true),
            (&["incomplete"], &["[5]", "[null]"], false),
            (&["jobs", "0"], OTHERS, true),
            (&["nodes", "g1"], OTHERS, true),
        ];
        for (path, kinds, may_lack) in all {
            for kind in *kinds {
                let damaged = with(&whole, path, Some(&parse(kind).unwrap()));
                let why = of(&damaged)
                    .map(drop)
                    .expect_err(&format!("{path:?} {kind}"));
                let why = why.to_string();
                let named = path.iter().rfind(|key| **key != "0").unwrap();
                assert!(why.starts_with("d.json: ") && why.contains(named), "{why}");
            }
            if !may_lack {
                let lacks = with(&whole, path, None);
                let why = of(&lacks)
                    .map(drop)
                    .expect_err(&format!("{path:?}"))
                    .to_string();
                assert!(why.contains("is missing"), "{why}");
            }
        }
        assert!(of(&parse(&dumps(&whole, ct_text::json::Style::default())).unwrap()).is_ok());
    }
}
