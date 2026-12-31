//! Each person's share of the disk time behind each measured export, how long they held it while
//! others waited, and what a cancel would take of it.
//!
//! Prometheus does the sums: every source's I/O costed by the disk's measured model, its I/Os as
//! well as its bytes. A person holds a mount while their share is the rule's or more and a
//! client of that mount is slow: a share is a load on the others only while someone waits.

mod sources;

use std::collections::{BTreeMap, BTreeSet, HashMap};

use ct_prom::api::{At, Error, Prometheus, host_of, value};
use ct_site::Site;
use ct_site::enforcement::REPORT_ONLY;
use ct_slurm::states::{IO_OVER, IO_SHARE};
use ct_term::measure::span;
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::number::{general, truncate};
use indexmap::IndexMap;

pub use self::sources::{Source, Targets, What};
use crate::rules::{self, Part, Row, State, Unread};

/// Each job's disk time a second there, by node: an estimate.
const JOB: &str = "job_mount:disk_seconds:rate5m";
/// The part of it that is proven, 0 where the node ran other people's jobs and its own fetches
/// do not bear the split out: what a cancel stands on.
const PROVEN: &str = "job_mount:disk_seconds_proven:rate5m";
const LOGIN: &str = "host_user_mount:login_disk_seconds:rate5m";
/// What the server measured from a node the person runs no job on: in their share, and never
/// cancelled, for there is no job to cancel.
const NODE: &str = "host_user_mount:unjobbed_disk_seconds:rate5m";
const SHARE: &str = "user_mount:disk_share:ratio5m";
const HEAVY: &str = "user_mount:disk_share:heavy";
/// Which of the two measures of a parallel filesystem's load each person is judged by there; no row
/// on a mount judged by its disk's time.
const MEASURE: &str = "user_mount_measure:fs_share:judged";
const DISK: &str = "disk";
const TOTAL: &str = "mount:disk_seconds:rate5m";
const BUSY: &str = "mount:disk_busy:ratio5m";
const SLOW: &str = "host_mount:io_slow";
const SLOW_AT: &str = "mount:io_slow_seconds";
/// The share and the slow nodes the rule judges by, as Prometheus holds them: the one copy.
const JUDGED: &str = "deepops_io_heavy_share";
const JUDGED_NODES: &str = "deepops_io_heavy_slow_nodes";
/// How finely the time a person held a mount is counted, and how lately counts as now.
const STEP: i64 = 60;
const NOW: i64 = 300;
/// The minutes a response's mean is taken over.
pub const SLOW_MINUTES: i64 = 5;
/// The minutes holding a mount is judged over.
pub const OVER_MINUTES: i64 = 15;
/// A source counts toward a cancel only when it is this part of the rule's share or more:
/// cancelling a smaller one changes nothing for the others.
pub const MATERIAL: f64 = 0.2;

/// A value as a string of `PromQL`.
pub fn quoted(value: &str) -> String {
    format!("\"{}\"", value.replace('\\', "\\\\").replace('"', "\\\""))
}

/// A figure with so many places; one of no number as "nan".
pub fn fixed(figure: f64, places: usize) -> String {
    if figure.is_nan() {
        "nan".to_owned()
    } else {
        format!("{figure:.places$}")
    }
}

/// A fraction in whole percent.
pub fn percent(fraction: f64) -> String {
    format!("{}%", fixed(100.0 * fraction, 0))
}

/// A job's disk time from one node.
#[derive(Debug, Clone, PartialEq)]
pub struct JobTime {
    pub host: String,
    pub job: String,
    pub seconds: f64,
}

/// A person on a mount.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Person {
    pub user: String,
    pub mount: String,
    /// The disk time a second of everything of theirs.
    pub seconds: f64,
    pub share: f64,
    pub jobs: Vec<JobTime>,
    pub proven: Vec<JobTime>,
    pub logins: Vec<(String, f64)>,
    pub nodes: Vec<(String, f64)>,
    /// Seconds they held the mount within the window.
    pub held: f64,
    /// Whether they hold it now.
    pub now: bool,
    /// The response time past which a client of the mount is slow, where Prometheus says it.
    pub slow_at: Option<f64>,
    /// What they are judged by there: [`DISK`], or one of the two measures of a parallel
    /// filesystem's load.
    pub measure: String,
}

impl Person {
    /// Their key on the mount: the cancel's record, the hour's line.
    pub fn key(&self) -> String {
        format!("io {} {}", self.user, self.mount)
    }
}

/// A measured mount.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Mount {
    pub total: f64,
    pub busy: Option<f64>,
    /// The nodes slow on it.
    pub slow: Vec<String>,
    pub slow_at: Option<f64>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Report {
    pub minutes: i64,
    pub window: i64,
    pub mounts: BTreeMap<String, Mount>,
    /// Everyone with any disk time on a mount, the heaviest share first.
    pub people: Vec<Person>,
    /// Whether Prometheus' rules say at all which part of a job's is proven.
    pub proven_known: bool,
}

/// The questions about everyone, or about one.
struct Asked<'p> {
    prometheus: &'p Prometheus,
    minutes: i64,
    /// The labels that pick them, "" for everyone.
    pick: String,
}

/// Who, on which mount.
type Who = (String, String);

fn label(sample: &Json, name: &str) -> String {
    sample.dig(&["metric", name]).text().to_owned()
}

fn who(sample: &Json) -> Who {
    (label(sample, "user"), label(sample, "mountpoint"))
}

impl Asked<'_> {
    fn mean(&self, record: &str, pick: &str) -> Result<Vec<(Json, f64)>, Error> {
        let minutes = self.minutes;
        let expression = format!("avg_over_time({record}{pick}[{minutes}m])");
        let samples = self.prometheus.query(&expression, At::Now)?.into_iter();
        Ok(samples
            .filter_map(|sample| Some((value(&sample)?, sample)))
            .map(|(value, sample)| (sample, value))
            .collect())
    }

    /// For how many of the last seconds each person held a mount.
    fn held(&self, seconds: i64) -> Result<HashMap<Who, f64>, Error> {
        let pick = &self.pick;
        let expression = format!("count_over_time({HEAVY}{pick}[{seconds}s:{STEP}s]) * {STEP}");
        let samples = self.prometheus.query(&expression, At::Now)?;
        let each = samples.iter();
        Ok(each
            .filter_map(|sample| Some((who(sample), value(sample)?)))
            .collect())
    }
}

/// The largest first.
fn largest<T>(mut items: Vec<T>, of: impl Fn(&T) -> f64) -> Vec<T> {
    items.sort_by(|one, other| of(other).total_cmp(&of(one)));
    items
}

impl Report {
    /// Everyone's disk time on the mounts over so many minutes (`user`'s alone when given), and
    /// how long each held a mount within the window, in seconds (0: not asked).
    pub fn collect(
        prometheus: &Prometheus,
        mounts: &[String],
        minutes: i64,
        window: i64,
        user: Option<&str>,
        site: &Site,
    ) -> Result<Self, Error> {
        let pick = user.filter(|user| !user.is_empty());
        let asked = Asked {
            prometheus,
            minutes,
            pick: pick.map_or_else(String::new, |user| format!("{{user={}}}", quoted(user))),
        };
        let mut mounts: BTreeMap<String, Mount> = mounts
            .iter()
            .map(|mount| (mount.clone(), Mount::default()))
            .collect();
        let mut people: IndexMap<Who, Person> = IndexMap::new();
        let jobs = asked.mean(JOB, &asked.pick)?;
        let proven = asked.mean(PROVEN, &asked.pick)?;
        let proven_known = !proven.is_empty() || jobs.is_empty();
        for (rows, is_proven) in [(jobs, false), (proven, true)] {
            for (sample, seconds) in rows {
                let who = who(&sample);
                if !mounts.contains_key(&who.1) {
                    continue;
                }
                let time = JobTime {
                    host: host_of(sample.get("metric")).to_owned(),
                    job: label(&sample, "job_id"),
                    seconds,
                };
                let person = people.entry(who).or_default();
                let times = if is_proven {
                    &mut person.proven
                } else {
                    &mut person.jobs
                };
                times.push(time);
            }
        }
        for (record, is_login) in [(LOGIN, true), (NODE, false)] {
            for (sample, seconds) in asked.mean(record, &asked.pick)? {
                let who = who(&sample);
                if !mounts.contains_key(&who.1) {
                    continue;
                }
                let person = people.entry(who).or_default();
                let times = if is_login {
                    &mut person.logins
                } else {
                    &mut person.nodes
                };
                times.push((host_of(sample.get("metric")).to_owned(), seconds));
            }
        }
        let shares = asked.mean(SHARE, &asked.pick)?;
        let shares: HashMap<Who, f64> = shares
            .iter()
            .map(|(sample, share)| (who(sample), *share))
            .collect();
        asked.mounts(&mut mounts, site)?;
        let judged_by = prometheus.query(&format!("{MEASURE}{}", asked.pick), At::Now)?;
        let judged_by: HashMap<Who, String> = judged_by
            .iter()
            .map(|sample| (who(sample), label(sample, "measure")))
            .collect();
        let (held, lately) = if window == 0 {
            (HashMap::new(), HashMap::new())
        } else {
            (asked.held(window)?, asked.held(NOW)?)
        };
        let mut rows = Vec::new();
        for (who, mut person) in people {
            let sum = |total: f64, seconds: &f64| total + seconds;
            let jobs = person.jobs.iter().map(|time| &time.seconds).fold(0.0, sum);
            let others = person.logins.iter().chain(&person.nodes);
            let others = others.map(|(_, seconds)| seconds).fold(0.0, sum);
            person.seconds = jobs + others;
            if who.0.is_empty() || who.0 == "root" || person.seconds <= 0.0 {
                continue;
            }
            person.share = shares.get(&who).copied().unwrap_or(0.0);
            person.jobs = largest(person.jobs, |time| time.seconds);
            person.logins = largest(person.logins, |(_, seconds)| *seconds);
            person.nodes = largest(person.nodes, |(_, seconds)| *seconds);
            person.held = held.get(&who).copied().unwrap_or(0.0);
            person.now = lately.get(&who).is_some_and(|seconds| *seconds > 0.0);
            person.slow_at = mounts.get(&who.1).and_then(|mount| mount.slow_at);
            let measure = judged_by.get(&who).filter(|measure| !measure.is_empty());
            person.measure = measure.cloned().unwrap_or_else(|| DISK.to_owned());
            (person.user, person.mount) = who;
            rows.push(person);
        }
        rows.sort_by(|one, other| {
            let by_share = other.share.total_cmp(&one.share);
            by_share.then_with(|| (&one.user, &one.mount).cmp(&(&other.user, &other.mount)))
        });
        Ok(Report {
            minutes,
            window,
            mounts,
            people: rows,
            proven_known,
        })
    }

    /// The people who hold a mount now and held it so many seconds or more within the window.
    pub fn heavy(&self, seconds: f64) -> Vec<&Person> {
        let people = self.people.iter();
        people
            .filter(|person| person.now && person.held >= seconds)
            .collect()
    }

    /// The mounts whose disk was so busy or more while none of the people held it: the load of
    /// many.
    pub fn saturated(&self, busy: f64, people: &[&Person]) -> Vec<(&str, f64)> {
        let each = self.mounts.iter().filter_map(|(mount, state)| {
            let own = state.busy.filter(|own| *own >= busy)?;
            let named = people.iter().any(|person| person.mount == *mount);
            (!named).then_some((mount.as_str(), own))
        });
        each.collect()
    }
}

/// Puts a figure of a mount in its place.
type Fill = fn(&mut Mount, f64);

impl Asked<'_> {
    fn mounts(&self, mounts: &mut BTreeMap<String, Mount>, site: &Site) -> Result<(), Error> {
        let fields: [(&str, Fill); 3] = [
            (TOTAL, |mount, value| mount.total = value),
            (BUSY, |mount, value| mount.busy = Some(value)),
            (SLOW_AT, |mount, value| mount.slow_at = Some(value)),
        ];
        for (record, set) in fields {
            for (sample, value) in self.mean(record, "")? {
                if let Some(mount) = mounts.get_mut(&label(&sample, "mountpoint")) {
                    set(mount, value);
                }
            }
        }
        for (sample, _) in self.mean(SLOW, "")? {
            let host = host_of(sample.get("metric"));
            if let Some(mount) = mounts.get_mut(&label(&sample, "mountpoint"))
                && !mount.slow.iter().any(|slow| slow == host)
            {
                mount.slow.push(host.to_owned());
            }
        }
        for mount in mounts.values_mut() {
            mount.slow.sort_by_cached_key(|host| site.host_key(host));
        }
        Ok(())
    }
}

/// What the rule judges by.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Judged {
    pub share: f64,
    /// How many nodes must be slow at once.
    pub slow_nodes: i64,
}

fn highest(prometheus: &Prometheus, record: &str) -> Result<Option<f64>, Error> {
    let samples = prometheus.query(&format!("max({record})"), At::Now)?;
    Ok(samples.first().and_then(value))
}

impl Judged {
    /// The share alone, for a reader that says nothing of the nodes; None as for [`Judged::read`].
    pub fn share(prometheus: &Prometheus) -> Result<Option<f64>, Error> {
        highest(prometheus, JUDGED)
    }

    /// As Prometheus' rule has it; None where its rules are older than this and say nothing of
    /// who holds a disk. One node where they predate the count.
    pub fn read(prometheus: &Prometheus) -> Result<Option<Self>, Error> {
        let Some(share) = Judged::share(prometheus)? else {
            return Ok(None);
        };
        let slow_nodes = highest(prometheus, JUDGED_NODES)?.map_or(1, truncate);
        Ok(Some(Judged { share, slow_nodes }))
    }
}

/// What "slow" is, in figures: a mount's mean response past so many seconds; the bare word only
/// where Prometheus names none.
pub fn slow_words(at: Option<f64>, language: Language) -> String {
    match at.filter(|at| *at != 0.0) {
        Some(at) => say(language, "응답 시간 {at:g}초 초과").replace("{at:g}", &general(at, 6)),
        None => say(language, "응답 지연").to_owned(),
    }
}

/// What holding a mount is, in figures.
pub fn over_words(judged: Judged, at: Option<f64>, language: Language) -> String {
    say(
        language,
        "{share} {percent} 이상, {slow} 노드 {nodes}대 이상",
    )
    .replace("{share}", say(language, IO_SHARE))
    .replace("{percent}", &percent(judged.share))
    .replace("{slow}", &slow_words(at, language))
    .replace("{nodes}", &judged.slow_nodes.to_string())
}

/// What a person's logins on a node do on a mount a second, by the measure they are judged by there:
/// a disk's bytes, or a parallel filesystem's load. 0 for none.
pub fn login_load(prometheus: &Prometheus, person: &Person, host: &str) -> Result<f64, Error> {
    let (user, mount) = (quoted(&person.user), quoted(&person.mount));
    let pick = format!("user={user},mountpoint={mount}");
    let query = if person.measure == DISK {
        format!(
            "host_user_mount:login_read_bytes:rate5m{{{pick}}} + host_user_mount:login_write_bytes:rate5m{{{pick}}}"
        )
    } else {
        let measure = &person.measure;
        format!("host_user_mount_measure:fs_login_load:rate5m{{{pick},measure=\"{measure}\"}}")
    };
    let samples = prometheus.query(&query, At::Now)?;
    let here = samples
        .iter()
        .filter(|sample| host_of(sample.get("metric")) == host);
    Ok(here.filter_map(value).fold(0.0, |total, load| total + load))
}

/// A cancel by the I/O rule, as the person is told of it.
#[derive(Debug, Clone, Copy)]
pub struct Cancelled<'c> {
    pub person: &'c Person,
    pub jobs: &'c [Source],
    /// The rule's share.
    pub share: f64,
    /// The nodes that were slow.
    pub slow: &'c [String],
    pub window: i64,
    /// How many seconds of holding the mount within the window did it.
    pub after: i64,
}

impl Cancelled<'_> {
    pub fn message(&self) -> String {
        let (person, korean) = (self.person, Language::Korean);
        let went = self.jobs.iter().fold(0.0, |total, job| total + job.share);
        let left = (person.share - went).max(0.0);
        let (after, window) = (span(self.after, korean), span(self.window, korean));
        let mut lines = vec![
            format!(
                "자동 취소: `{}` {IO_OVER} 누적 {after} (최근 {window})",
                person.mount
            ),
            format!(
                "- 내 {IO_SHARE}: {} (기준 {})",
                percent(person.share),
                percent(self.share)
            ),
        ];
        if !self.slow.is_empty() {
            let slow = slow_words(person.slow_at, korean);
            lines.push(format!("- {slow} 노드: {}대", self.slow.len()));
        }
        lines.push("취소:".to_owned());
        lines.extend(self.jobs.iter().map(Source::line));
        lines.push(format!("남은 내 {IO_SHARE}: {}", percent(left)));
        lines.join("\n")
    }
}

const RULE: &str = "io-heavy";

/// The kinds of source whose cancel the site only records for now: by the rule's setting, and in
/// words.
const REPORTED: [(&str, &str); 2] = [
    ("cancel_jobs", "잡"),
    ("end_processes", "로그인 노드 프로세스"),
];

/// The rule's levels: what holding a mount is, and the time of it, added up within a window,
/// that a cancel comes at.
struct Levels<'r> {
    rule: &'r Json,
    judged: Judged,
    /// The hours of holding a mount that a cancel comes at, 0 for none.
    cancel: f64,
    /// The hours they are added up within.
    window: f64,
}

impl Levels<'_> {
    fn words(&self, slow_at: Option<f64>, language: Language) -> String {
        let over = over_words(self.judged, slow_at, language);
        if self.cancel == 0.0 {
            return over;
        }
        let hours = |hours: f64| span(truncate(hours * 3600.0), language);
        let mut text = say(language, "{over}: 누적 {held} 자동 취소 (최근 {window})")
            .replace("{over}", &over)
            .replace("{held}", &hours(self.cancel))
            .replace("{window}", &hours(self.window));
        let reported = REPORTED
            .iter()
            .filter(|(name, _)| self.rule.get(name).text() == "report");
        let reported: Vec<&str> = reported.map(|(_, kind)| say(language, kind)).collect();
        if !reported.is_empty() {
            let only = say(language, REPORT_ONLY);
            text = format!("{text}, {}: {only}", reported.join(", "));
        }
        text
    }
}

/// Where a person stands on each measured mount: their share over the last minutes and how long
/// they held it within the rule's window. Their logins on the nodes that can end processes count
/// toward a cancel as their jobs do: which process it will be is that node's to say.
pub fn measure(asked: &rules::Asked<'_>) -> Result<Row, Unread> {
    let language = asked.language;
    let rule = asked.part("io").filter(|rule| rule.get("mounts").truthy());
    let Some(rule) = rule else {
        return Ok(Row::off(language, RULE));
    };
    let Some(prometheus) = asked.prometheus else {
        let why = Unread::NoPrometheus.why();
        return Ok(Row::unknown(language, RULE, why));
    };
    let Some(judged) = Judged::read(prometheus)? else {
        return Ok(Row::unknown(language, RULE, "Prometheus의 I/O 규칙 없음"));
    };
    let texts = |name: &str| -> Vec<String> {
        let items = rule.get(name).items().iter();
        items.map(|item| item.text().to_owned()).collect()
    };
    let hours = |name: &str| rule.get(name).as_float().filter(|hours| *hours != 0.0);
    let levels = Levels {
        rule,
        judged,
        cancel: hours("cancel_after_hours").unwrap_or(0.0),
        window: hours("cancel_window_hours").unwrap_or(3.0),
    };
    let minutes = truncate(rule.get("minutes").as_float().unwrap_or(0.0));
    let window = truncate(levels.window * 3600.0);
    let mut mounts = texts("mounts");
    let report = Report::collect(
        prometheus,
        &mounts,
        minutes,
        window,
        Some(asked.user),
        asked.site,
    )?;
    let logins: BTreeSet<String> = texts("login_hosts").into_iter().collect();
    mounts.sort();
    let part = |mount: String| {
        let slow_at = report.mounts.get(&mount).and_then(|state| state.slow_at);
        let limit = levels.words(slow_at, language);
        let share = |share: f64| format!("{} {}", say(language, IO_SHARE), percent(share));
        let mut mine = report.people.iter();
        let Some(mine) = mine.find(|person| person.user == asked.user && person.mount == mount)
        else {
            return Part::new(mount, share(0.0), limit, State::Ok);
        };
        let figure = say(language, "{share}, 누적 {held}")
            .replace("{share}", &share(mine.share))
            .replace("{held}", &span(truncate(mine.held), language));
        if !mine.now || mine.held < ct_text::number::float(minutes * 60) {
            return Part::new(mount, figure, limit, State::Ok);
        }
        let gone = BTreeSet::new();
        let takes = || {
            !Targets::of(mine, judged.share, &gone, &logins, asked.site)
                .take
                .is_empty()
        };
        if levels.cancel != 0.0 && takes() {
            let due = say(language, "자동 취소 대상");
            return Part::new(mount, figure, limit, State::Act).when(due);
        }
        Part::new(mount, figure, limit, State::Warn)
    };
    let parts = mounts.into_iter().map(part).collect();
    Ok(Row::places(language, RULE, parts))
}
