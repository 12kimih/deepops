//! Ending what a rule forbids on this host, and saying that it was ended.
//!
//! A rule that forbids a thing ends it at once: the program that measures the thing ends what
//! it found in the same run, so what is forbidden is judged once. An end is published for
//! [`KEEP`] seconds, kept from one run to the next in the producer's own textfile; an alert
//! reads it, and the person is told from that alert.
//!
//! Nothing is ended of an account the host has no name for: who is exempt is known by name, and a
//! silent directory made an exempt administrator a number, whose processes were ended. How many
//! a rule left for that is published while it is so, and an alert reads it.
//!
//! No process is signalled by its number. A descriptor of it is opened first, then it is looked
//! at once more (still the process that was judged, still what the rule forbids), so nothing
//! else can take the number in between.

use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Mutex, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use ct_prom::textfile::Series;
use ct_site::enforcement::Mode;
use ct_sys::accounts;
use ct_sys::exits::numbered;
use ct_text::number;
use rustix::io::Errno;
use rustix::process::{Pid, PidfdFlags, Signal, pidfd_open, pidfd_send_signal};

use crate::{host, unix_http};

/// How long a process has to end after SIGTERM before SIGKILL, and how often it is looked at.
const GRACE: Duration = Duration::from_secs(10);
const POLL: Duration = Duration::from_millis(200);
/// How many are ended at a time.
const WORKERS: usize = 16;
const SERIES: &str = "rule_ended_timestamp_seconds";
const UNNAMED: &str = "rule_unnamed_accounts";
/// How long an end is published: the alert that tells the person stands well within it.
const KEEP: f64 = 3600.0;
/// Clock ticks a second in /proc: Linux gives every program 100, whatever the kernel's own are.
pub(crate) const TICKS: f64 = 100.0;

/// The fields of a /proc/PID/stat.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Stat<'a> {
    pub(crate) comm: &'a str,
    /// From the third field on.
    rest: &'a str,
}

impl<'a> Stat<'a> {
    const STATE: usize = 0;
    pub(crate) const PARENT: usize = 1;
    pub(crate) const SESSION: usize = 3;
    pub(crate) const TERMINAL: usize = 4;
    const FLAGS: usize = 6;
    /// The CPU time of the process and of the children it has reaped: four fields.
    pub(crate) const CPU: usize = 11;
    const START: usize = 19;

    /// None for a text that is no stat. The name may hold spaces and parentheses, and the other
    /// fields follow its last ")".
    pub(crate) fn new(text: &'a str) -> Option<Self> {
        let (start, end) = (text.find('(')?, text.rfind(')')?);
        let stat = Stat {
            comm: text.get(start + 1..end)?,
            rest: text.get(end + 1..)?,
        };
        stat.field(Self::START).map(|_| stat)
    }

    /// A field, by its place after the name.
    pub(crate) fn field(&self, place: usize) -> Option<&'a str> {
        self.rest.split_ascii_whitespace().nth(place)
    }

    pub(crate) fn number(&self, place: usize) -> i64 {
        let field = self.field(place);
        field.and_then(number::parse_int).unwrap_or_default()
    }

    pub(crate) fn state(&self) -> &'a str {
        self.field(Self::STATE).unwrap_or_default()
    }

    /// Whether it is a thread of the kernel's own: it has no program and no arguments.
    pub(crate) fn is_kernel(&self) -> bool {
        const PF_KTHREAD: i64 = 0x0020_0000; // include/linux/sched.h
        self.number(Self::FLAGS) & PF_KTHREAD != 0
    }

    /// When the process started, in ticks since the boot: with its number, which process it is.
    pub(crate) fn start(&self) -> &'a str {
        self.field(Self::START).unwrap_or_default()
    }

    /// For how many seconds the process has run, so long after the boot.
    pub(crate) fn running_for(&self, uptime: f64) -> f64 {
        uptime - number::float(self.number(Self::START)) / TICKS
    }
}

/// A process as it was judged.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Judged<'a> {
    pub(crate) pid: u32,
    pub(crate) start: &'a str,
}

impl Judged<'_> {
    /// Whether it has ended: nothing has its number, another process does, or only its exit
    /// status is left (a zombie). A stat that says nothing is no sign of the one judged.
    fn gone(self, proc_root: &Path) -> bool {
        let text = host::of(proc_root, self.pid, "stat").unwrap_or_default();
        Stat::new(&text)
            .is_none_or(|stat| stat.start() != self.start || matches!(stat.state(), "Z" | "X"))
    }

    fn number(self) -> Option<Pid> {
        i32::try_from(self.pid).ok().and_then(Pid::from_raw)
    }
}

/// Why something was not ended.
#[derive(Debug, thiserror::Error)]
pub(crate) enum Refusal {
    /// It is no longer what the rule forbids.
    #[error("{0}")]
    Spared(String),
    #[error("{}", numbered(.0))]
    Signal(io::Error),
    #[error(transparent)]
    Daemon(#[from] unix_http::Error),
    /// A daemon refused to.
    #[error("{0}")]
    Refused(String),
}

/// What a call on a process gives, None once there is no such process.
fn alive<T>(result: Result<T, Errno>) -> Result<Option<T>, Refusal> {
    match result {
        Ok(value) => Ok(Some(value)),
        Err(Errno::SRCH) => Ok(None),
        Err(error) => Err(Refusal::Signal(error.into())),
    }
}

/// Ends a process: SIGTERM, then SIGKILL if it is still there after [`GRACE`], then as long
/// again for it to go. Whether it is gone: one in uninterruptible sleep takes no signal until
/// that wait ends, so a sent SIGKILL is not an ended process. `judge` is asked once the
/// descriptor is open, and refuses a process that may not be ended (any more).
pub(crate) fn end(
    process: Judged<'_>,
    proc_root: &Path,
    judge: impl Fn() -> Result<(), Refusal>,
) -> Result<bool, Refusal> {
    let Some(number) = process.number() else {
        return Ok(true);
    };
    let Some(held) = alive(pidfd_open(number, PidfdFlags::empty()))? else {
        return Ok(true);
    };
    if process.gone(proc_root) {
        return Ok(true);
    }
    judge()?;
    for signal in [Signal::TERM, Signal::KILL] {
        if alive(pidfd_send_signal(&held, signal))?.is_none() {
            return Ok(true);
        }
        let until = Instant::now() + GRACE;
        let ended = loop {
            if process.gone(proc_root) {
                break true;
            }
            if Instant::now() >= until {
                break false;
            }
            thread::sleep(POLL);
        };
        if ended {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Asks a process to reap its children (SIGCHLD) while it is still that process; whether it
/// was asked. One that cannot be asked is said to be left, as one that is gone.
pub(crate) fn nudge(process: Judged<'_>, proc_root: &Path) -> bool {
    let held = process
        .number()
        .and_then(|number| pidfd_open(number, PidfdFlags::empty()).ok());
    held.is_some_and(|held| {
        !process.gone(proc_root) && pidfd_send_signal(&held, Signal::CHILD).is_ok()
    })
}

/// A thing a run found of a rule.
#[derive(Debug, Clone)]
pub(crate) struct Item<T> {
    pub(crate) user: String,
    /// Known by its number from a list of the site's own, so the lack of a name spares nothing.
    pub(crate) listed: bool,
    /// The thing in words, for the record.
    pub(crate) what: String,
    pub(crate) thing: T,
}

/// Carries out a rule on what a run found. On enforce `end_one` ends each, [`WORKERS`] at a
/// time (a unit's time is short, and one may take twice [`GRACE`]), and one that fails is left;
/// on any other mode all are left, and so is what is of an account without a name
/// ([`accounts::is_unnamed`]) that is not listed: who is exempt is known by name. (Ended, left);
/// each end and each failure is one line to `log`, and the accounts without a name are one.
pub(crate) fn act<T: Sync>(
    mode: Mode,
    rule: &str,
    found: Vec<Item<T>>,
    end_one: impl Fn(&T) -> Result<bool, Refusal> + Sync,
    log: impl Fn(&str),
) -> (Vec<Item<T>>, Vec<Item<T>>) {
    if found.is_empty() || mode != Mode::Enforce {
        return (Vec::new(), found);
    }
    let is_spared = |item: &Item<T>| !item.listed && accounts::is_unnamed(&item.user);
    let (spared, found): (Vec<_>, Vec<_>) = found.into_iter().partition(is_spared);
    let news = note_spared(rule, &spared);
    if !news.is_empty() {
        log(&format!(
            "{rule}: nothing ended of UID {}: no name here (the directory does not answer, or the account is gone)",
            news.join(", ")
        ));
    }
    let mut results = at_once(&found, |item| end_one(&item.thing));
    let (mut ended, mut left) = (Vec::new(), spared);
    for (place, item) in found.into_iter().enumerate() {
        let (done, said) = match results.remove(&place) {
            Some(Ok(true)) => (true, "ended".to_owned()),
            Some(Err(why)) => (false, format!("not ended: {why}")),
            Some(Ok(false)) | None => (false, "still there after SIGKILL".to_owned()),
        };
        log(&format!("{rule}: {} of {}: {said}", item.what, item.user));
        if done { &mut ended } else { &mut left }.push(item);
    }
    (ended, left)
}

/// The accounts without a name each rule left alone in this run, until [`ended_series`] publishes
/// how many: a rule may be carried out in several goes.
static SPARED: Mutex<BTreeMap<String, BTreeSet<String>>> = Mutex::new(BTreeMap::new());

/// Notes the accounts of these for the rule; the ones it had not noted before.
fn note_spared<T>(rule: &str, spared: &[Item<T>]) -> Vec<String> {
    // Taken from a lock whose holder panicked too: a name is in the set or not.
    let mut noted = SPARED.lock().unwrap_or_else(PoisonError::into_inner);
    let users: BTreeSet<_> = spared.iter().map(|item| item.user.clone()).collect();
    let known = noted.entry(rule.to_owned()).or_default();
    let news = users.difference(known).cloned().collect();
    known.extend(users);
    news
}

/// What `work` gives for each of the items, by its place, some at a time.
fn at_once<I: Sync, R: Send>(items: &[I], work: impl Fn(&I) -> R + Sync) -> BTreeMap<usize, R> {
    let next = AtomicUsize::new(0);
    let worker = || {
        let mut done = Vec::new();
        loop {
            let place = next.fetch_add(1, Ordering::Relaxed);
            match items.get(place) {
                Some(item) => done.push((place, work(item))),
                None => return done,
            }
        }
    };
    thread::scope(|scope| {
        let count = WORKERS.min(items.len());
        let workers: Vec<_> = (0..count).map(|_| scope.spawn(worker)).collect();
        // A worker that panicked ended the program: there is nothing else to join.
        let done = workers.into_iter().filter_map(|worker| worker.join().ok());
        done.flatten().collect()
    })
}

/// The labels of an end, its rule left out.
pub(crate) type Labels = Vec<(&'static str, String)>;

/// Series and what each says.
pub(crate) type Values = BTreeMap<Series, String>;

/// The ends of a rule to publish: those of this run, and those of the producer's last textfile
/// that are younger than [`KEEP`]; and how many accounts without a name the rule left alone.
pub(crate) fn ended_series(rule: &str, ended: &[Labels], kept: &Values, now: f64) -> Values {
    let own = |series: &Series| {
        let of_rule = |(key, value): &(String, String)| key == "rule" && value == rule;
        series.name == SERIES && series.labels.iter().any(of_rule)
    };
    let mut out: Values = kept
        .iter()
        .filter(|(series, _)| own(series))
        .filter_map(|(series, at)| Some((series.clone(), number::parse_float(at)?)))
        .filter(|(_, at)| (0.0..KEEP).contains(&(now - at)))
        .map(|(series, at)| (series, number::truncate(at).to_string()))
        .collect();
    let spared = SPARED
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .remove(rule)
        .unwrap_or_default();
    if !spared.is_empty() {
        let series = Series::new(UNNAMED, &[("rule", rule)]);
        out.insert(series, spared.len().to_string());
    }
    for labels in ended {
        let mut all: Vec<_> = labels
            .iter()
            .map(|(key, value)| (*key, value.as_str()))
            .collect();
        all.push(("rule", rule));
        out.insert(Series::new(SERIES, &all), number::truncate(now).to_string());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_that_looks_like_the_fields_is_a_name() {
        let text = format!("7 (a) R 1 (b) S 1 7 7 5 {}100 0", "0 ".repeat(14));
        let stat = Stat::new(&text).unwrap();
        assert_eq!(
            (stat.comm, stat.state(), stat.start()),
            ("a) R 1 (b", "S", "100")
        );
        assert!(Stat::new("7 (a) S 1").is_none());
        assert!(Stat::new(") (").is_none());
    }

    #[test]
    fn a_kernel_thread_is_known_by_its_flags() {
        let stat = |flags| format!("7 (x) S 2 0 0 0 -1 {flags} {}100 0", "0 ".repeat(12));
        for (flags, is) in [
            ("69238880", true),
            ("2129984", true),
            ("4194560", false),
            ("0", false),
        ] {
            assert_eq!(Stat::new(&stat(flags)).unwrap().is_kernel(), is, "{flags}");
        }
    }

    #[test]
    fn a_process_that_cannot_be_read_is_never_signalled() {
        // This very process, by a /proc that has nothing of it.
        let own = Judged {
            pid: std::process::id(),
            start: "1",
        };
        let asked = || -> Result<(), Refusal> { panic!("judged although it is not the process") };
        assert!(end(own, Path::new("/nonexistent"), asked).unwrap());
    }

    #[test]
    fn one_that_the_judge_refuses_stays() {
        let text = host::of(Path::new("/proc"), std::process::id(), "stat").unwrap();
        let own = Judged {
            pid: std::process::id(),
            start: Stat::new(&text).unwrap().start(),
        };
        let refused = end(own, Path::new("/proc"), || {
            Err(Refusal::Spared("mine".to_owned()))
        });
        assert_eq!(refused.unwrap_err().to_string(), "mine");
    }
}
