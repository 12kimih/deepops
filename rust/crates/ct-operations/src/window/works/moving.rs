//! A directory everyone wrote into, each top-level entry moved into its owner's home by a rename
//! each, the empty directory removed.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use ct_storage::move_to_owners::{self, Done, Plan};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;

use super::Told;
use crate::ended;
use crate::window::config::check_settings;
use crate::window::jobs::{Fate, Job, in_order};
use crate::window::run::{Leave, Run};
use crate::window::stop::Stop;
use crate::window::text;

pub(super) const KIND: &str = "move_to_owners";

pub(crate) struct Moving {
    /// The directory, as the config writes it.
    pub(super) source: String,
    pub(super) home_root: String,
    removes_source: bool,
    config: move_to_owners::Config,
}

/// What a person's jobs have to do with the move.
#[derive(Default)]
struct Mine<'a> {
    jobs: Vec<(Fate, String)>,
    moves: BTreeSet<&'a str>,
}

impl Moving {
    pub(super) fn read(work: &Map) -> Result<Self, String> {
        let keys = move_to_owners::KEYS;
        check_settings(work, keys.needed, keys.optional)?;
        let config = move_to_owners::Config::new(work, "work").map_err(|why| why.to_string())?;
        let text = |key: &str| work.get(key).map(Json::text).unwrap_or_default().to_owned();
        Ok(Moving {
            source: text("source"),
            home_root: text("home_root"),
            removes_source: work.get("remove_source").is_some_and(Json::truthy),
            config,
        })
    }

    fn apply(&self, _: &Leave) -> Result<Done, Failure> {
        self.config.apply()
    }

    fn plan(&self) -> Result<Plan, String> {
        self.config.plan().map_err(|why| ended::words(&why))
    }

    /// Each person with a job, running or still to start, that works under an entry to be moved,
    /// with the entry's new path and what happens to each job: a script that names the old path
    /// fails after the window.
    pub(super) fn tells(&self, run: &Run<'_>, jobs: &[Job]) -> Vec<Told> {
        let Ok(plan) = self.plan() else {
            return Vec::new();
        };
        let shown = |path: &Path| path.to_string_lossy().into_owned();
        let moves: BTreeMap<String, String> = plan
            .moves
            .iter()
            .map(|each| (shown(&each.path), shown(&each.to)))
            .collect();
        let mut people: BTreeMap<&str, Mine<'_>> = BTreeMap::new();
        for job in jobs {
            let Some(fate) = job.fate(run.start) else {
                continue;
            };
            let hit = moves.keys().filter(|old| job.works_under(old));
            let hit: Vec<&str> = hit.map(String::as_str).collect();
            if !hit.is_empty() {
                let mine = people.entry(&job.user).or_default();
                mine.jobs.push((fate, job.id.clone()));
                mine.moves.extend(hit);
            }
        }
        let told = people.into_iter().map(|(user, mine)| {
            let of = |fate: Fate| {
                let jobs = mine.jobs.iter().filter(|(own, _)| *own == fate);
                in_order(jobs.map(|(_, id)| id.clone()))
            };
            let (running, pending) = (of(Fate::Cancelled), of(Fate::Pending));
            let moves = moves
                .iter()
                .filter(|(old, _)| mine.moves.contains(old.as_str()));
            let moves: Vec<(String, String)> =
                moves.map(|(old, new)| (old.clone(), new.clone())).collect();
            Told {
                user: user.to_owned(),
                text: text::moved(run.start, run.stated_end(), &moves, &running, &pending),
                jobs: mine.jobs.into_iter().map(|(_, id)| id).collect(),
            }
        });
        told.collect()
    }

    pub(super) fn is_done(&self) -> bool {
        let gone = !self.removes_source || Path::new(&self.source).symlink_metadata().is_err();
        self.plan().is_ok_and(|plan| plan.moves.is_empty()) && gone
    }

    pub(super) fn refusals(&self) -> Vec<String> {
        let plan = match self.plan() {
            Ok(plan) => plan,
            Err(why) => return vec![why],
        };
        let kept = plan
            .kept
            .iter()
            .map(|path| format!("stays, its owner is no active person: {}", path.display()));
        let blocked = plan.blocked.iter().map(|path| {
            format!(
                "stays, its destination exists or is not its owner's own directory: {}",
                path.display()
            )
        });
        kept.chain(blocked).collect()
    }

    pub(super) fn carry(&self, run: &mut Run<'_>, label: &str) -> Result<(), Stop> {
        let leave = run.take(&format!("move the entries of {}", self.source), None)?;
        let done = self.apply(&leave);
        let done = done.map_err(|why| Stop::Skip(ended::words(&why)))?;
        for each in &done.moved {
            run.log(&format!(
                "{label}: {} -> {}",
                each.path.display(),
                each.to.display()
            ))?;
        }
        for path in done.kept.iter().chain(&done.blocked) {
            run.note(&format!(
                "{label}: {} stays (owner not an active person, its destination exists, its place \
                 there is not the owner's own, or it cannot be renamed)",
                path.display()
            ))?;
        }
        Ok(())
    }
}
