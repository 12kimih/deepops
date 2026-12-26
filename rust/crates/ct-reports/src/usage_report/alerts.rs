//! The alerts that name a person: a job a rule is on is cancelled, and each person is told once of
//! what was done, with the disk limits they reached and the files that were removed, in one message
//! a run. What still runs is written into the administrators' record alone.
//!
//! A job Slurm judged never to run is judged anew before it is cancelled. Slurm looks at none of
//! them again (priority 0), so a `slurm.conf` wrong for a moment would leave a good one so for good:
//! an update of the job gives it its place in the queue back, and only what Slurm finds never to
//! run a second time goes.

mod window;

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use ct_notify::notices::{Memory, due, kind};
use ct_notify::slack::Slack;
use ct_prom::textfile::{self, Change, Series};
use ct_site::enforcement::Mode;
use ct_site::rules::{self, by_id};
use ct_slurm::acting::{self, On};
use ct_slurm::jobs::{self, Select};
use ct_slurm::read::Kind;
use ct_slurm::states::JobState;
use ct_slurm::{Error, placing};
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::{Map, object};
use ct_text::number::truncate;
use ct_usage::person_alerts::{Item, Kind as Alert, collect, rule_of};
use indexmap::IndexMap;

use super::begun::{self, Begun};
use super::disk::Due;
use super::kept::Kept;
use super::{RECENT, Reports, STANDING, joined, journal, reached, went_on};
use crate::ladder::{self, Outcome, Target};
use crate::words;

/// How long after Slurm was asked to judge a job anew it is looked at again, and after how long
/// (the runs between were held back) Slurm is asked once more.
const ASKED_FOR: f64 = 600.0;
const ASKED_UNTIL: f64 = 7200.0;
const REJUDGED: &str = "slurm_usage_report_jobs_rejudged_total";

/// What the runs keep between them.
struct State {
    file: Kept,
    /// The member IDs looked up.
    users: Map,
    told: Map,
    cancelled: Map,
    /// The jobs Slurm judges anew.
    asked: Map,
    /// Since when each rule is on enforce.
    enforced: Map,
    begun: Map,
}

impl State {
    fn read(file: Kept) -> Self {
        State {
            users: file.map("users"),
            told: file.map("told"),
            cancelled: file.map("cancelled"),
            asked: file.map("asked"),
            enforced: file.map("enforced"),
            begun: begun::of(&file),
            file,
        }
    }

    /// Whether a job needs nothing more of a run: cancelled, or on its way there.
    fn is_known(&self, job: &str) -> bool {
        let of = [&self.cancelled, &self.asked, &self.begun];
        of.iter().any(|jobs| jobs.contains_key(job))
    }

    /// Whether a cancel begun is known to have gone.
    fn has_gone(&self, job: &str) -> bool {
        let begun = self.begun.get(job);
        begun.is_some_and(|begun| begun.get("went").truthy())
    }

    /// Takes the cancels of a message out of those begun ([`begun::telling`]).
    fn telling(&mut self, parts: &[Part]) -> Result<(), Failure> {
        let jobs = parts.iter().filter_map(|part| part.job.as_deref());
        if begun::telling(&mut self.begun, jobs) {
            self.save()?;
        }
        Ok(())
    }

    fn save(&self) -> Result<(), Failure> {
        let map = |map: &Map| Json::Map(map.clone());
        self.file.save_as([
            ("users", map(&self.users)),
            ("told", map(&self.told)),
            ("cancelled", map(&self.cancelled)),
            ("asked", map(&self.asked)),
            ("enforced", map(&self.enforced)),
            ("begun", map(&self.begun)),
        ])
    }
}

/// An alert's job, where a rule on enforce cancels it.
fn job_of(item: &Item) -> Option<&str> {
    let is_ours = matches!(item.kind, Alert::GpuPerNode | Alert::UnrunnableJob);
    Some(item.job_id()).filter(|job| is_ours && !job.is_empty())
}

impl Reports<'_> {
    fn mode_of(&self, kind: Alert) -> Mode {
        match kind {
            Alert::GpuPerNode => self.config.jobs.gpu_per_node,
            Alert::UnrunnableJob => self.config.jobs.unrunnable,
            _ => Mode::Report,
        }
    }

    /// Cancels the job of an item; the item as it is told, cancelled and with its rule's level,
    /// when it went. What it says is in the state before the cancel, so a run that ends from here
    /// on leaves it to the next. A level Prometheus does not give is left out: it holds no cancel
    /// back and ends no run after one.
    fn cancel_item(
        &self,
        item: Item,
        target: Target<'_>,
        state: &mut State,
        now: f64,
        failures: &mut Vec<String>,
    ) -> Result<Option<Item>, Failure> {
        let (rule, job) = (item.kind.id(), target.id);
        let level = item.kind.limit(Some(&self.prometheus()), Language::Korean);
        let level = went_on(level.map_err(Failure::from), failures, |why| {
            format!("the level of {rule}: {why}")
        })?;
        let item = item.cancelled(level);
        let begun = Begun {
            user: &item.user,
            rule,
            label: job,
            said: item.message(),
            key: Some(item.key()),
            is_told: Some(item.is_told()),
            is_process: false,
        };
        state.begun.insert(job, begun.record(now));
        state.save()?;
        let done = ladder::cancel(self.slurm, target, rule, failures);
        match done {
            Outcome::Cancelled => {
                begun::went(&mut state.begun, job);
                let record = object([
                    ("t", truncate(now).into()),
                    ("user", item.user.as_str().into()),
                    ("label", job.into()),
                    ("rule", rule.into()),
                ]);
                state.cancelled.insert(job, record);
                let (user, host) = (&item.user, &item.host);
                journal(&format!("cancelled job {job} of {user} ({rule}) on {host}"));
            }
            Outcome::Left => drop(state.begun.remove(job)),
            Outcome::Unknown => {}
        }
        state.save()?;
        Ok((done == Outcome::Cancelled).then_some(item))
    }

    /// What became of the jobs Slurm was asked to judge anew: those it found never to run again are
    /// cancelled now, their items given. One that a change of the cluster left behind is first
    /// offered to each of the partitions it was given in turn, and judged there. One back in its
    /// queue is told nobody and counted: many at once mean a `slurm.conf` that was wrong for a while.
    fn judged_again(
        &self,
        state: &mut State,
        partitions: &[Json],
        now: f64,
        failures: &mut Vec<String>,
    ) -> Result<Vec<Item>, Failure> {
        let mut asked: Vec<(String, Json)> = state
            .asked
            .iter()
            .map(|(job, record)| (job.to_string(), record.clone()))
            .collect();
        asked.sort_by(|a, b| a.0.cmp(&b.0));
        let (mut out, mut back) = (Vec::new(), 0);
        for (job, mut record) in asked {
            let waited = now - record.get("t").as_float().unwrap_or(0.0);
            if waited < ASKED_FOR {
                continue;
            }
            let found = match acting::records(self.slurm, &job) {
                Ok(found) => found,
                Err(why) => {
                    failures.push(format!("asking what Slurm judged of {job}: {why}"));
                    if waited > ASKED_UNTIL {
                        state.asked.remove(&job);
                    }
                    continue;
                }
            };
            state.asked.remove(&job);
            let Some(now_is) = acting::named(&job, &found).filter(|_| waited <= ASKED_UNTIL) else {
                continue;
            };
            if !placing::unrunnable(now_is, partitions) {
                let ended = JobState::of(now_is.get("job_state")).has("CANCELLED");
                back += i64::from(!ended);
                continue;
            }
            if self.offered(&job, &mut record, now_is) {
                if let Json::Map(record) = &mut record {
                    record.insert("t", truncate(now).into());
                }
                state.asked.insert(job, record);
                continue;
            }
            let of = |key: &str| record.get(key).text().to_owned();
            let user = of("user");
            let left = record.get("left").truthy();
            let item = Item::unrunnable(&user, &of("host"), &job, left);
            let same = |record: &Json| placing::unrunnable(record, partitions);
            let target = Target {
                on: On::Waiting,
                same: Some(&same),
                ..Target::of(&job, &user)
            };
            // Right before the scancel it is read again: Slurm's reason still the same.
            out.extend(self.cancel_item(item, target, state, now, failures)?);
        }
        let path = Path::new(&self.config.rejudged_textfile);
        if !self.config.rejudged_textfile.is_empty() && (back > 0 || !path.exists()) {
            let change = Change {
                add: BTreeMap::from([(Series::new(REJUDGED, &[]), back)]),
                ..Change::default()
            };
            if let Err(why) = textfile::count(path, change) {
                let why = words::of(&why);
                failures.push(format!("counting the jobs back in the queue: {why}"));
            }
        }
        Ok(out)
    }

    /// Whether a job was offered to the next of the partitions left in its record, which that is
    /// taken out of. One that Slurm refuses it for is passed over.
    fn offered(&self, job: &str, asked: &mut Json, record: &Json) -> bool {
        let user = asked.get("user").text().to_owned();
        let Json::Map(asked) = asked else {
            return false;
        };
        while let Some(Json::List(to)) = asked.get_mut("to")
            && !to.is_empty()
        {
            let to = to.remove(0).text().to_owned();
            match acting::offer(self.slurm, record, &to) {
                Ok(_) => {
                    journal(&format!(
                        "offered job {job} of {user} to {to}: a change of the cluster left it behind"
                    ));
                    return true;
                }
                Err(why) => journal(&format!("job {job} of {user} was refused in {to}: {why}")),
            }
        }
        false
    }

    /// Where else a job that can never run may be offered; None for one submitted since what places
    /// jobs last changed. Nobody knows when that was where no slurm.conf is read.
    fn left_behind(&self, record: &Json, partitions: &[Json], now: f64) -> Option<Vec<String>> {
        let since = placing::policy_since().unwrap_or(now);
        let policy = self.site.get("submit_policy");
        placing::of_before(record, since).then(|| placing::elsewhere(record, partitions, policy))
    }

    /// Asks Slurm to judge anew the job of an item that can never run, or offers it elsewhere at
    /// once where Slurm goes on trying it; false where that could not be asked.
    fn ask_again(
        &self,
        item: &Item,
        state: &mut State,
        partitions: &[Json],
        now: f64,
        failures: &mut Vec<String>,
    ) -> bool {
        let (job, user) = (item.job_id(), item.user.as_str());
        let asked = acting::records(self.slurm, job).and_then(|found| {
            let own = |job: &&Json| {
                job.get("user_name").text() == user && placing::unrunnable(job, partitions)
            };
            let Some(found) = acting::named(job, &found).filter(own) else {
                return Ok(None);
            };
            let mut asked = Map::from_iter([
                ("t", Json::from(truncate(now))),
                ("user", user.into()),
                ("host", item.host.as_str().into()),
            ]);
            if let Some(to) = self.left_behind(found, partitions, now) {
                asked.insert("left", true.into());
                asked.insert("to", to.into());
            }
            let mut asked = Json::Map(asked);
            // Slurm's own judgement it may take back; what it goes on trying it did not judge.
            if placing::unrunnable(found, &[]) {
                acting::judge_again(self.slurm, found)?;
                let rule = item.kind.id();
                journal(&format!(
                    "asked Slurm to judge job {job} of {user} anew ({rule})"
                ));
            } else {
                self.offered(job, &mut asked, found);
            }
            Ok(Some(asked))
        });
        match asked {
            Ok(asked) => {
                if let Some(asked) = asked {
                    state.asked.insert(job, asked);
                }
                true
            }
            Err(why) => {
                failures.push(format!("asking Slurm to judge {job} anew: {why}"));
                false
            }
        }
    }

    /// Cancels the jobs that alerts name, each rule by its mode; the items as they are told: a
    /// cancelled job's with that outcome, and without those of jobs that had ended (their alert
    /// stands for a while), were cancelled earlier or are being judged anew. The run that first
    /// finds a rule on enforce says what it would cancel, and the next one cancels.
    fn cancel_jobs(
        &self,
        items: Vec<Item>,
        state: &mut State,
        now: f64,
        failures: &mut Vec<String>,
    ) -> Result<Vec<Item>, Failure> {
        let mut begins = Vec::new();
        for (kind, key) in [
            (Alert::GpuPerNode, "gpu_per_node"),
            (Alert::UnrunnableJob, "unrunnable"),
        ] {
            if self.mode_of(kind) != Mode::Enforce {
                state.enforced.remove(key);
            } else if !state.enforced.contains_key(key) {
                state.enforced.insert(key, truncate(now).into());
                begins.push(kind);
            }
        }
        if self.mode_of(Alert::UnrunnableJob) != Mode::Enforce {
            state.asked = Map::new();
        }
        let is_ours =
            |item: &Item| job_of(item).is_some() && self.mode_of(item.kind) == Mode::Enforce;
        let any = !state.asked.is_empty() || items.iter().any(is_ours);
        let why = if any { self.held_back(now) } else { None };
        let is_unrunnable = |item: &Item| item.kind == Alert::UnrunnableJob && is_ours(item);
        let judges = !state.asked.is_empty() || items.iter().any(is_unrunnable);
        let mut partitions = None;
        if why.is_none() && judges {
            match self.slurm.load(Kind::Partitions) {
                Ok(reply) => partitions = Some(reply),
                Err(why) => failures.push(format!("reading the partitions: {why}")),
            }
        }
        let partitions = partitions.as_ref().map_or(&[][..], |reply| reply.records());
        let mut out = match &why {
            Some(why) => {
                journal(&format!("no job is cancelled for an alert now: {why}"));
                Vec::new()
            }
            None => self.judged_again(state, partitions, now, failures)?,
        };
        for item in items {
            let job = item.job_id().to_owned();
            if !is_ours(&item) {
                out.push(item);
            } else if state.is_known(&job) {
            } else if why.is_some() || begins.contains(&item.kind) {
                if why.is_none() {
                    journal(&format!(
                        "would cancel job {job} of {} ({}) on {}: the rule is on enforce since this \
                         run, the next one cancels",
                        item.user,
                        item.kind.id(),
                        item.host
                    ));
                }
                out.push(item);
            } else if item.kind == Alert::UnrunnableJob {
                if !self.ask_again(&item, state, partitions, now, failures) {
                    out.push(item);
                }
            } else {
                let (before, user) = (failures.len(), item.user.clone());
                let target = Target::of(&job, &user);
                let done = self.cancel_item(item.clone(), target, state, now, failures)?;
                match done {
                    Some(done) => out.push(done),
                    // It still runs: the administrators' record.
                    None if failures.len() > before => out.push(item),
                    None => {}
                }
            }
        }
        Ok(out)
    }

    /// What else the run tells: each source that fails is said and stops nothing.
    fn others(&self, now: f64, failures: &mut Vec<String>) -> Result<Vec<Due>, Failure> {
        let mut others = Vec::new();
        let limits = self.disk_due(now);
        others
            .extend(went_on(limits, failures, |why| format!("the disk limits: {why}"))?.flatten());
        let removed = self.purged_due(now);
        others.extend(went_on(removed, failures, |why| {
            format!("the scratch removals: {why}")
        })?);
        Ok(others)
    }

    /// Moves the waiting jobs left on a `QoS` the site renamed to its new name, each time some come
    /// back: one preempted or requeued waits on the `QoS` it ran on, and the submit policy sees no
    /// job but at its submission. Its owner's request is as it was, so nobody is told.
    fn onto_new_qos(&self, failures: &mut Vec<String>) {
        let rules = rules::load(&rules::path()).unwrap_or_default();
        let renamed = rules.get("qos_renamed").and_then(Json::as_map);
        let Some(renamed) = renamed.filter(|renamed| !renamed.is_empty()) else {
            return;
        };
        let read = || {
            let jobs = self.slurm.load(Kind::JobsDetail)?;
            let config = self.slurm.load(Kind::Config)?;
            Ok::<_, Error>((jobs, config, self.slurm.load(Kind::Nodes)?))
        };
        let (jobs, config, nodes) = match read() {
            Ok(read) => read,
            Err(error) => {
                return failures.push(format!("reading the jobs on a renamed QoS: {error}"));
            }
        };
        let (select, threads) = (Select::of(Some(&config)), jobs::partition_threads(&nodes));
        let policy = self.site.get("submit_policy");
        for job in jobs.records() {
            let on = job.get("partition").text().split(',');
            let most = on.map(|name| threads.get(name).copied().unwrap_or(1)).max();
            let lacks = jobs::onto_new_qos(job, renamed, policy, most.unwrap_or(1), select);
            if lacks.is_empty() {
                continue;
            }
            let what = format!(
                "job {} of {}",
                jobs::label(job),
                job.get("user_name").text()
            );
            if let Err(error) = acting::update_waiting(self.slurm, job, &lacks) {
                // It may have started meanwhile: the next run looks again.
                journal(&format!(
                    "{what} was not moved to its QoS's new name: {error}"
                ));
                continue;
            }
            let has = lacks.iter().map(|(key, value)| format!("{key} {value}"));
            let has: Vec<String> = has.collect();
            let was = job.get("qos").text();
            journal(&format!("{what}, on {was}, now has {}", has.join(", ")));
        }
    }

    /// The run on the alerts.
    pub(super) fn alerts(&self) -> Result<(), Failure> {
        let now = time::now();
        let mut items = collect(&self.prometheus(), None, self.site)?;
        let mut slack = self.client();
        if self.asked.to.is_some() {
            for item in &items {
                self.preview_text(&mut slack, &item.message())?;
            }
            return Ok(());
        }
        let mut state = State::read(Kept::beside(self, "alerts.json")?);
        // A kind no rule has any more: its notices are dropped here.
        state.told.retain(|key, _| kind(rule_of(key)).is_some());
        state.cancelled.retain(|_, one| {
            let at = one.get("t").as_float().unwrap_or(0.0);
            matches!(one, Json::Map(_)) && now - at < RECENT
        });
        let mut failures = Vec::new();
        let sends = !self.asked.dry_run && self.config.sends_notices();
        let (mut others, mut late) = (Vec::new(), Vec::new());
        if !self.asked.dry_run {
            self.onto_new_qos(&mut failures);
            // What a run that was killed cancelled is told with this one's.
            late = self.left_over(&mut state.begun, now, &mut failures);
            for (job, record) in &late {
                let mut one = begun::as_cancelled(record);
                one.insert("label", job.as_str().into());
                one.insert("rule", record.get("rule").clone());
                state.cancelled.insert(job.as_str(), Json::Map(one));
            }
            items = self.cancel_jobs(items, &mut state, now, &mut failures)?;
        }
        if sends {
            others = self.others(now, &mut failures)?;
        }
        let keys: Vec<String> = items.iter().map(Item::key).collect();
        let current: Vec<&str> = keys.iter().map(String::as_str).collect();
        // An alert fires on after its condition: once it is gone, its thing cleared.
        let memory = Memory {
            clear: Some(0.0),
            ..STANDING
        };
        let new = due(&current, &mut state.told, &now.into(), memory);
        let new: BTreeSet<String> = new.into_iter().map(str::to_owned).collect();
        let found = items.iter().zip(&keys);
        let found = found.filter(|(_, key)| new.contains(*key));
        let mut parts: Vec<(&str, bool, Part)> = found
            .map(|(item, key)| {
                let part = Part {
                    rule: item.kind.id(),
                    key: key.clone(),
                    text: item.message(),
                    of: None,
                    // One whose outcome nobody can tell yet stays among those begun.
                    job: Some(item.job_id().to_owned()).filter(|job| state.has_gone(job)),
                };
                (item.user.as_str(), item.is_told(), part)
            })
            .collect();
        parts.extend(late.iter().filter_map(|(job, record)| {
            let text = |key: &str| record.get(key).text();
            let kind = Alert::of(text("rule"))?;
            let key = Some(text("key")).filter(|key| !key.is_empty());
            let part = Part {
                rule: kind.id(),
                key: key.unwrap_or(job).to_owned(),
                text: text("said").to_owned(),
                of: None,
                job: Some(job.clone()),
            };
            // As its own run judged it; a record from before that was kept says nothing of it.
            let is_told = record.find("told").map(Json::truthy);
            let is_told = is_told.unwrap_or(kind != Alert::UnrunnableJob);
            Some((text("user"), is_told, part))
        }));
        if !sends {
            parts.clear();
        }
        if !self.asked.dry_run {
            // A cancel nobody is to be told of (any more) is done with.
            let left = parts.iter().filter_map(|(_, _, part)| part.job.as_deref());
            begun::told_but(&mut state.begun, &left.collect());
            state.save()?;
        }
        let mut people: IndexMap<String, Vec<Part>> = IndexMap::new();
        for (user, is_told, part) in parts {
            if is_told {
                people.entry(user.to_owned()).or_default().push(part);
                continue;
            }
            let done = note(&mut slack, &mut state, user, &part, now);
            went_on(done, &mut failures, |why| {
                format!("recording {user}: {why}")
            })?;
        }
        for (at, other) in others.iter().enumerate() {
            for (user, parts) in &other.people {
                let own = people.entry(user.clone()).or_default();
                own.extend(parts.iter().map(|(rule, key, text)| Part {
                    rule,
                    key: key.clone(),
                    text: text.clone(),
                    of: Some(at),
                    job: None,
                }));
            }
        }
        for (user, parts) in &people {
            let rules: BTreeSet<&str> = parts.iter().map(|part| part.rule).collect();
            let kind = match (rules.len(), rules.first()) {
                (1, Some(rule)) => rule,
                _ => "alerts",
            };
            let texts: Vec<(&str, &str)> = parts
                .iter()
                .map(|part| (part.rule, part.text.as_str()))
                .collect();
            let events: Vec<(String, String)> = parts
                .iter()
                .map(|part| (part.rule.to_owned(), part.key.clone()))
                .collect();
            let mut tell = || {
                let member = self.member(&mut slack, &mut state.users, user);
                let Some(member) = reached(member)? else {
                    return Ok(());
                };
                state.telling(parts)?;
                let sent = Self::send_to(&mut slack, (user, &member), kind, &texts, &events);
                if reached(sent)?.is_none() {
                    return Ok(());
                }
                for part in parts {
                    let record = match part.of.and_then(|at| others.get_mut(at)) {
                        Some(other) => &mut other.told,
                        None => &mut state.told,
                    };
                    record.insert(part.key.as_str(), truncate(now).into());
                }
                // As each is told, so that a run that ends here tells nobody again.
                state.save()?;
                others.iter().try_for_each(Due::save)
            };
            went_on(tell(), &mut failures, |why| {
                format!("notifying {user}: {why}")
            })?;
            state.telling(parts)?;
        }
        if !self.asked.dry_run {
            others.iter().try_for_each(Due::save)?;
            state.save()?;
        }
        joined(&failures)
    }
}

/// One matter of a person's message.
struct Part {
    rule: &'static str,
    key: String,
    text: String,
    /// Which of the other records it is noted in; None for the alerts' own.
    of: Option<usize>,
    /// The job whose cancel it tells of.
    job: Option<String>,
}

/// Writes what still runs, or what nobody is told of, into the administrators' record alone, and
/// notes it.
fn note(
    slack: &mut Slack,
    state: &mut State,
    user: &str,
    part: &Part,
    now: f64,
) -> Result<(), Failure> {
    state.telling(std::slice::from_ref(part))?;
    let (text, blocks) = match by_id(part.rule) {
        Some(rule) => ct_notify::cards::notice(rule, &part.text),
        None => (part.text.clone(), Vec::new()),
    };
    if reached(slack.record(part.rule, user, &text, &blocks))?.is_some() {
        state.told.insert(part.key.as_str(), truncate(now).into());
        state.save()?;
    }
    Ok(())
}
