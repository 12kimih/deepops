//! The rule on a disk whose clients are slow: who holds it for so long within its window has their
//! largest jobs there cancelled, and their login processes on this host ended, until what is left
//! of theirs is under the rule's share. They are told afterwards.
//!
//! Who holds a disk is Prometheus' judgement, by the share it publishes, and the cancel reads that
//! same share. A job goes by its proven part alone.

mod would;

use std::collections::{BTreeMap, BTreeSet};

use ct_notify::cards::person;
use ct_site::enforcement::Mode;
use ct_slurm::states::IO_SHARE;
use ct_sys::exits::Failure;
use ct_sys::{output, time};
use ct_term::measure::span;
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::json::{Map, object};
use ct_text::number::truncate;
use ct_usage::io_report::{Cancelled, Judged, Person, Report, Source, Targets, What, percent};
use indexmap::IndexMap;

use super::begun::{self, Begun};
use super::kept::Kept;
use super::logins;
use super::{RECENT, Reports, joined, journal, reached, went_on};
use crate::ladder::{self, Clock, Memory, Outcome, Target};

const RULE: &str = "io-heavy";
const HOUR: f64 = 3600.0;

/// What an hour's line says of a disk whose load was heavy: a person's share of it, or how busy it
/// was where nobody was past the share.
fn said(user: &str, share: f64) -> String {
    if user.is_empty() {
        return format!("disk busy {}", percent(share));
    }
    format!(
        "{} {} {}",
        say(Language::English, IO_SHARE),
        person(user),
        percent(share)
    )
}

/// A source as the journal names it.
fn named(source: &Source) -> String {
    match &source.what {
        What::Job(job) => format!("job {job}"),
        What::Process { comm, pid, .. } => format!("process {comm} (PID {pid})"),
        What::Login { .. } | What::Node => source.id(),
    }
}

/// What a source is called in the hour's record.
fn short(source: &Source) -> String {
    match &source.what {
        What::Job(job) => job.clone(),
        What::Process { comm, .. } => format!("process {comm}"),
        What::Login { .. } | What::Node => source.id(),
    }
}

fn is_job(source: &Source) -> bool {
    matches!(source.what, What::Job(_))
}

fn host(source: &Source) -> &str {
    source.hosts.first().map_or("", String::as_str)
}

/// One person's hold of a disk, with what of theirs the rule takes.
struct Holder<'p> {
    person: &'p Person,
    take: Vec<Source>,
    is_due: bool,
}

/// What the runs of the rule keep between them.
struct State {
    file: Kept,
    /// The member IDs looked up.
    users: Map,
    /// The disks whose load was heavy lately, for the hour's line.
    recent: Map,
    /// Since when each holder holds a disk.
    holders: Map,
    cancelled: Map,
    begun: Map,
    /// What each login process had moved at the last run.
    processes: Map,
    /// What a cancel on report only would have taken, and the day the list of it is of.
    would: Map,
    day: Map,
}

impl State {
    /// Takes the cancels of a message out of those begun ([`begun::telling`]).
    fn telling(&mut self, got: &[(String, Vec<String>)]) -> Result<(), Failure> {
        let ids = got.iter().flat_map(|(_, ids)| ids);
        if begun::telling(&mut self.begun, ids.map(String::as_str)) {
            self.save()?;
        }
        Ok(())
    }

    fn read(file: Kept) -> Self {
        State {
            users: file.map("users"),
            recent: file.map("recent"),
            holders: file.map("holders"),
            cancelled: file.map("cancelled"),
            begun: begun::of(&file, &[]),
            processes: file.map("procs"),
            would: file.map("would"),
            day: file.map("would_day"),
            file,
        }
    }

    fn save(&self) -> Result<(), Failure> {
        let map = |map: &Map| Json::Map(map.clone());
        self.file.save_as([
            ("users", map(&self.users)),
            ("recent", map(&self.recent)),
            ("holders", map(&self.holders)),
            ("cancelled", map(&self.cancelled)),
            ("begun", map(&self.begun)),
            ("procs", map(&self.processes)),
            ("would", map(&self.would)),
            ("would_day", map(&self.day)),
        ])
    }
}

/// What a run knows of the disks.
struct Seen<'p> {
    report: &'p Report,
    /// The rule's share.
    share: f64,
    window: i64,
    after: i64,
}

impl Seen<'_> {
    fn message(&self, person: &Person, gone: &[Source]) -> String {
        let slow = self.report.mounts.get(&person.mount);
        Cancelled {
            person,
            jobs: gone,
            share: self.share,
            slow: slow.map(|mount| mount.slow.as_slice()).unwrap_or_default(),
            window: self.window,
            after: self.after,
        }
        .message()
    }
}

impl Reports<'_> {
    fn mode_of_source(&self, source: &Source) -> Mode {
        if is_job(source) {
            self.config.io.jobs
        } else {
            self.config.io.processes
        }
    }

    /// Cancels a job, or ends a login process of this host.
    fn take(
        &self,
        source: &Source,
        person: &Person,
        failures: &mut Vec<String>,
    ) -> Result<Outcome, Failure> {
        self.mode_of_source(source)
            .require(&format!("cancel {}", source.id()))?;
        Ok(match &source.what {
            What::Job(job) => {
                let target = Target::of(job, &person.user);
                ladder::cancel(self.slurm, target, RULE, failures)
            }
            What::Process { key, pid, comm, .. } => {
                let what = format!("{}'s process {pid} ({comm})", person.user);
                let ended = match logins::uid_of(&person.user) {
                    Some(uid) => logins::end(key, uid),
                    None => Ok(false),
                };
                match ended {
                    Ok(true) => return Ok(Outcome::Cancelled),
                    Ok(false) => failures.push(format!("ending {what}: still there after SIGKILL")),
                    Err(why) => failures.push(format!("ending {what}: {why}")),
                }
                Outcome::Left
            }
            What::Login { .. } | What::Node => Outcome::Left,
        })
    }

    /// The jobs of the holders that Slurm runs no more: a cancel of one would say the rule ended
    /// what had gone already.
    fn ended(&self, holders: &[&Person]) -> Result<BTreeSet<String>, ct_slurm::Error> {
        let running = self.slurm.run(&[
            "squeue",
            "--all",
            "--noheader",
            "--states=RUNNING,SUSPENDED",
            "--format=%A",
        ])?;
        let running: BTreeSet<&str> = running.split_whitespace().collect();
        let theirs = holders.iter().flat_map(|person| &person.jobs);
        let theirs = theirs.filter(|time| !running.contains(time.job.as_str()));
        Ok(theirs.map(|time| time.job.clone()).collect())
    }

    #[expect(clippy::too_many_lines, reason = "one run, a step after another")]
    pub(super) fn io(&self) -> Result<(), Failure> {
        let (now, rule) = (time::now(), &self.config.io);
        if rule.mounts.is_empty() {
            return Ok(());
        }
        let (window, after) = (rule.window_hours * HOUR, rule.after_hours * HOUR);
        let prometheus = self.prometheus();
        let Some(share) = Judged::share(&prometheus)? else {
            return Err(Failure::NoAnswer(
                "the I/O rule's share is unknown to Prometheus (its rules are older than this tool): \
                 deploy the monitoring"
                    .to_owned(),
            ));
        };
        let mut report = Report::collect(
            &prometheus,
            &rule.mounts,
            rule.minutes,
            truncate(window),
            None,
            self.site,
        )?;
        let mut slack = self.client();
        let mut state = State::read(Kept::beside(self, "io.json")?);
        let recent = |record: &Json| now - record.get("t").as_float().unwrap_or(0.0) < RECENT;
        state.cancelled.retain(|_, record| recent(record));
        let is_preview = self.asked.is_preview();
        let mut failures = Vec::new();
        // What a run that was killed cancelled is told now, and in the hour's record.
        let late = if is_preview {
            Vec::new()
        } else {
            self.left_over(&mut state.begun, now, &mut failures)
        };
        for (key, record) in &late {
            let record = Json::Map(begun::as_cancelled(record));
            state.cancelled.insert(key.as_str(), record);
        }
        // Everyone who held a mount within the window: a holder first sampled in the run of their
        // cancel would have no figure in it.
        logins::name(&mut report.people, &rule.login_host, &mut state.processes);
        let report = report;
        let holding: Vec<&Person> = report.people.iter().filter(|person| person.now).collect();
        let held: BTreeMap<String, f64> = holding
            .iter()
            .map(|person| (person.key(), person.held))
            .collect();
        let memory = Memory {
            forget: window,
            stale: window,
        };
        ladder::track(&held, &mut state.holders, now, memory, Clock::AddedUp);
        let mut gone: BTreeSet<String> = state.cancelled.keys().map(str::to_owned).collect();
        let mut cancels = after > 0.0;
        if cancels && !holding.is_empty() {
            match self.ended(&holding) {
                Ok(ended) => gone.extend(ended),
                Err(why) => {
                    failures.push(format!(
                        "asking Slurm which jobs run, so nothing was cancelled: {why}"
                    ));
                    cancels = false;
                }
            }
        }
        if cancels && !report.proven_known && holding.iter().any(|person| !person.jobs.is_empty()) {
            failures.push(
                "Prometheus records no proven part of any job (job_mount:disk_seconds_proven:rate5m), \
                 its rules are older than this tool, so no job was cancelled: deploy the monitoring"
                    .to_owned(),
            );
        }
        let mut holders: BTreeMap<String, Holder<'_>> = BTreeMap::new();
        let mut unproven = Vec::new();
        let mut unmeasured = Vec::new();
        for person in &holding {
            let targets = if cancels {
                Targets::of(person, share, &gone, &BTreeSet::new(), self.site)
            } else {
                Targets::default()
            };
            let since = state
                .holders
                .get(&person.key())
                .unwrap_or(&Json::Null)
                .get("since");
            let since = since.as_float().unwrap_or(now);
            let is_due = !targets.take.is_empty() && ladder::is_due(since, now, after);
            unproven.push((person, targets.unproven));
            unmeasured.push((person, targets.unmeasured));
            let holder = Holder {
                person,
                take: targets.take,
                is_due,
            };
            holders.insert(person.key(), holder);
        }
        for (person, passed) in unproven.iter().filter(|(_, passed)| !passed.is_empty()) {
            let jobs: Vec<String> = passed.iter().map(Source::id).collect();
            output::say(&format!(
                "usage-report: {}'s jobs {} are not cancelled: their part of nodes shared with others \
                 is an estimate their own fetches do not bear out",
                person.user,
                jobs.join(", ")
            ));
        }
        if rule.processes == Mode::Enforce {
            for (person, passed) in &unmeasured {
                for source in passed {
                    if let What::Process { pid, comm, .. } = &source.what {
                        failures.push(format!(
                            "{}'s process {pid} ({comm}) on {} is not ended: its I/O was not measured \
                             (a /proc/<pid>/io or the user slice's io.stat unread)",
                            person.user,
                            host(source)
                        ));
                    }
                }
            }
        }
        let seen = Seen {
            report: &report,
            share,
            window: truncate(window),
            after: truncate(after),
        };
        if self.asked.to.is_some() {
            for holder in holders.values().filter(|holder| holder.is_due) {
                let real = self.enforced(&holder.take);
                if !real.is_empty() {
                    let text = seen.message(holder.person, &real);
                    self.preview_text(&mut slack, &text)?;
                }
            }
            return Ok(());
        }
        let mut told: IndexMap<&str, Vec<(String, Vec<String>)>> = IndexMap::new();
        for (key, record) in &late {
            let said = record.get("said").text().to_owned();
            let own = told.entry(record.get("user").text()).or_default();
            own.push((said, vec![key.clone()]));
        }
        for (key, holder) in &holders {
            if is_preview || !holder.is_due {
                continue;
            }
            let person = holder.person;
            self.note_reports(&holder.take, person, &mut state.would, now);
            let mut went = Vec::new();
            for source in self.enforced(&holder.take) {
                let (id, name) = (source.id(), short(&source));
                let begun = Begun {
                    user: &person.user,
                    rule: RULE,
                    label: &name,
                    said: seen.message(person, std::slice::from_ref(&source)),
                    key: None,
                    is_told: None,
                    is_process: !is_job(&source),
                };
                state.begun.insert(id.as_str(), begun.record(now));
                state.save()?;
                match self.take(&source, person, &mut failures)? {
                    Outcome::Cancelled => {
                        begun::went(&mut state.begun, &id);
                        went.push(source);
                    }
                    Outcome::Left => drop(state.begun.remove(&id)),
                    Outcome::Unknown => {}
                }
                state.save()?;
            }
            if went.is_empty() {
                continue;
            }
            state.holders.remove(key);
            for source in &went {
                let record = object([
                    ("t", truncate(now).into()),
                    ("user", person.user.as_str().into()),
                    ("label", short(source).into()),
                ]);
                state.cancelled.insert(source.id(), record);
                journal(&format!(
                    "cancelled {} of {} ({RULE}): {} of {}, held {}",
                    named(source),
                    person.user,
                    percent(source.share),
                    person.mount,
                    span(truncate(person.held), Language::Korean)
                ));
            }
            let ids = went.iter().map(Source::id).collect();
            let text = seen.message(person, &went);
            told.entry(&person.user).or_default().push((text, ids));
        }
        if !told.is_empty() && !self.config.sends_notices() {
            begun::told_but(&mut state.begun, &BTreeSet::new());
            state.save()?;
            told.clear();
        }
        for (user, got) in told {
            let texts: Vec<&str> = got.iter().map(|(text, _)| text.as_str()).collect();
            let ids = got.iter().flat_map(|(_, ids)| ids);
            let events: Vec<(String, String)> =
                ids.map(|id| (RULE.to_owned(), id.clone())).collect();
            let parts = [(RULE, texts.join("\n"))];
            let parts: Vec<(&str, &str)> =
                parts.iter().map(|(rule, text)| (*rule, &**text)).collect();
            let mut tell = || {
                let member = self.member(&mut slack, &mut state.users, user);
                let Some(member) = reached(member)? else {
                    return Ok(());
                };
                state.telling(&got)?;
                let whom = (user, member.as_str());
                let sent = Self::send_to(&mut slack, whom, "io-cancelled", &parts, &events);
                reached(sent).map(drop)
            };
            went_on(tell(), &mut failures, |why| {
                format!("telling {user} of the cancel: {why}")
            })?;
            state.telling(&got)?;
        }
        if is_preview {
            return joined(&failures);
        }
        state.recent = self.recent(std::mem::take(&mut state.recent), &report, now);
        let day = self.list_would(&mut slack, &mut state, now, &mut failures)?;
        state.day = Map::from_iter([("day", Json::from(day))]);
        state.save()?;
        joined(&failures)
    }

    fn enforced(&self, sources: &[Source]) -> Vec<Source> {
        let enforced = |source: &&Source| self.mode_of_source(source) == Mode::Enforce;
        sources.iter().filter(enforced).cloned().collect()
    }

    /// The disks whose load was heavy, for the hour's line: who was past the share long enough, and
    /// each disk that was busy with nobody past it.
    fn recent(&self, mut recent: Map, report: &Report, now: f64) -> Map {
        recent.retain(|_, record| {
            let at = record.get("t").as_float().unwrap_or(0.0);
            matches!(record, Json::Map(_)) && now - at < RECENT
        });
        let mut note = |key: String, mount: &str, said: String| {
            let record = object([
                ("t", truncate(now).into()),
                ("mount", mount.into()),
                ("said", said.into()),
            ]);
            recent.insert(key, record);
        };
        let minutes = ct_text::number::float(self.config.io.minutes) * 60.0;
        let people = report.heavy(minutes);
        for person in &people {
            note(
                person.key(),
                &person.mount,
                said(&person.user, person.share),
            );
        }
        for (mount, busy) in report.saturated(self.config.io.busy, &people) {
            note(format!("busy {mount}"), mount, said("", busy));
        }
        recent
    }
}
