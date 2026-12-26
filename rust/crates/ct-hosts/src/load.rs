//! What a person runs on a login node that loads what every host shares: the scheduler, asked
//! over and over, and the shared storage, weighed file by file.
//!
//! slurmctld holds a person's requests to a rate and the client waits and asks again, so a loop
//! goes on for days. It is counted by what happens, never by a name: `watch`, a shell script
//! and a Python loop alike, by the question and not the client (one redraw of `sq` asks several
//! things of each cluster it shows). A tool that weighs a tree reads every entry of it from the
//! file servers, which `usage storage` answers at once; one a schedule started is left, since
//! nobody waits for it and what started it reads its answer.
//!
//! Never ended: the shell that leads a session on a terminal. A span starts again when a run
//! does not find the program (one run missed is forgiven).

mod sample;

use std::collections::{BTreeMap, HashSet};
use std::fmt;
use std::fs;
use std::io::ErrorKind;
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;
use std::sync::LazyLock;

use ct_prom::textfile::Series;
use ct_site::enforcement::Mode;
use ct_slurm::read::ASK_SECONDS;
use ct_sys::exits::Failure;
use ct_sys::procfs::{self, Opened};
use ct_sys::{files, output};
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};
use ct_text::number::{float, round, truncate};
use ct_text::text::words;
use ct_walk::unescaped;
use regex::Regex;

use crate::fixed;
use crate::forbidden::{Labels, Stat, Values, ended_series};
use crate::host::name_of;
use crate::leftovers::processes::{Process, Processes, read, tree};
use crate::leftovers::{Found, Moment, Section, end_login, labels, published, series, unsaved};

const RULE: &str = "login-load";
const SERIES: &str = "host_evidence_login_load_processes";
/// The tools that weigh a tree, by their program.
const SIZE_PROGRAMS: [&str; 9] = [
    "du", "ncdu", "dust", "gdu", "dua", "diskus", "pdu", "dutree", "erd",
];
const SHELLS: [&str; 8] = ["bash", "zsh", "sh", "dash", "fish", "tcsh", "csh", "ksh"];
/// The daemons that start a person's scheduled commands.
const SCHEDULERS: [&str; 3] = ["cron", "crond", "atd"];
/// A unit of the person's own systemd manager (a timer's service).
static OWN_SERVICE: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"/user@\d+\.service/.*\.service(/|$)"));
/// How often a program that keeps to the rate may ask within one sample: its first question
/// falls anywhere in it.
const ALLOWED: u64 = sample::SECONDS.div_euclid(ASK_SECONDS) + 1;
/// Seconds between two runs that found it, at most, for one span.
const GAP: f64 = 150.0;
/// How far up a process's parents are followed.
const HOPS: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    /// Asks Slurm the same question more often than every [`ASK_SECONDS`], in every run.
    Polling,
    /// Weighs a tree on shared storage.
    TreeSize,
}

impl Kind {
    fn name(self) -> &'static str {
        match self {
            Kind::Polling => "polling",
            Kind::TreeSize => "tree-size",
        }
    }
}

impl fmt::Display for Kind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.name())
    }
}

/// The rule's part of the config.
#[derive(Debug, Clone)]
pub(crate) struct Config {
    polling: Mode,
    tree_size: Mode,
    /// For how long a program asks before it is a loop.
    polling_seconds: f64,
    /// How long a program weighs before it is ended.
    size_seconds: f64,
    state: String,
    people: (i64, i64),
    /// The types of the shared file systems.
    filesystems: Vec<String>,
}

const KEYS: [&str; 6] = [
    "modes",
    "state",
    "people_uids",
    "filesystems",
    "polling_minutes",
    "size_seconds",
];
/// Since 2026-12-26 the rate is [`ASK_SECONDS`], what `sq` keeps to as well.
const RETIRED: &str = "polling_per_minute";

impl Config {
    /// The section of a config, checked: each kind's mode, the thresholds with their defaults.
    pub(crate) fn read(config: &Map, place: &str) -> Result<Self, Failure> {
        let mut config = config.clone();
        config.remove(RETIRED);
        let section = Section {
            config: &config,
            place,
            name: "login_load",
        };
        let modes = section.map("modes")?;
        let state = section.text("state")?.to_owned();
        section.list("people_uids")?;
        section.list("filesystems")?;
        let filesystems = section.texts("filesystems")?;
        let kinds = [Kind::Polling, Kind::TreeSize];
        section.only(&KEYS, modes, &kinds.map(Kind::name))?;
        let polling_minutes = section.number("polling_minutes", 10.0)?;
        let size_seconds = section.number("size_seconds", 60.0)?;
        let (mut polling, mut tree_size) = (Mode::Off, Mode::Off);
        for (kind, value) in modes {
            let mode = section.mode(kind, value)?;
            if kind == Kind::Polling.name() {
                polling = mode;
            } else {
                tree_size = mode;
            }
        }
        Ok(Config {
            polling,
            tree_size,
            polling_seconds: polling_minutes * 60.0,
            size_seconds,
            state,
            people: section.people()?,
            filesystems,
        })
    }

    fn mode(&self, kind: Kind) -> Mode {
        match kind {
            Kind::Polling => self.polling,
            Kind::TreeSize => self.tree_size,
        }
    }
}

/// For how long a program has asked, and when a run last found it.
#[derive(Debug, Clone, Copy)]
struct Span {
    since: Moment,
    last: Option<Moment>,
}

type Spans = BTreeMap<String, Span>;

fn load(path: &str) -> Spans {
    let unread = || {
        output::say(&format!(
            "host-evidence: {RULE}: {path} does not read; every span starts again"
        ));
        Json::Null
    };
    let state = match fs::read(path) {
        Ok(bytes) => String::from_utf8(bytes)
            .ok()
            .and_then(|text| json::parse(&text).ok())
            .unwrap_or_else(unread),
        Err(error) if error.kind() == ErrorKind::NotFound => Json::Null,
        Err(_) => unread(),
    };
    let spans = state.as_map().map(Map::iter).into_iter().flatten();
    spans
        .filter_map(|(key, span)| {
            let since = Moment::read(span.get("since"))?;
            let last = Moment::read(span.get("last"));
            Some((key.to_owned(), Span { since, last }))
        })
        .collect()
}

fn save(path: &str, spans: &Spans) -> Result<(), Failure> {
    let json = |span: &Span| {
        object([
            ("since", span.since.json()),
            ("last", span.last.map(Moment::json).into()),
        ])
    };
    let state = Json::Map(
        spans
            .iter()
            .map(|(key, span)| (key.as_str(), json(span)))
            .collect(),
    );
    let style = Style {
        sort_keys: true,
        ..Style::default()
    };
    files::write_atomic(Path::new(path), &(dumps(&state, style) + "\n"), 0o600)
}

/// The mount points of the file systems of these types, as bytes: a path is any.
fn shared_mounts(proc_root: &Path, filesystems: &[String]) -> Result<Vec<Vec<u8>>, Failure> {
    let path = proc_root.join("self/mounts");
    let table = fs::read(&path).map_err(|error| Failure::file(&path, error))?;
    let table = String::from_utf8_lossy(&table);
    let mounts = table
        .lines()
        .filter_map(|line| match words(line).as_slice() {
            [_, place, kind, ..] if filesystems.iter().any(|own| own == kind) => {
                Some(unescaped(place).into_bytes())
            }
            _ => None,
        });
    Ok(mounts.collect())
}

fn is_under(path: &[u8], mount: &[u8]) -> bool {
    let end = mount
        .iter()
        .rposition(|&b| b != b'/')
        .map_or(0, |at| at + 1);
    let root = mount.get(..end).unwrap_or_default();
    path == mount
        || path
            .strip_prefix(root)
            .is_some_and(|rest| rest.starts_with(b"/"))
}

/// Whether a process has a directory under one of the mounts open now, by the flag it was opened
/// with: a stat of it would wait for a file server that does not answer.
fn reads_shared(proc_root: &Path, pid: u32, mounts: &[Vec<u8>]) -> bool {
    let pid = pid.to_string();
    // A process that went, or whose descriptors are not ours to see, reads nothing.
    let Ok(mut entries) = fs::read_dir(proc_root.join(&pid).join("fd")) else {
        return false;
    };
    entries.any(|entry| {
        let Ok(entry) = entry else { return false };
        let is_shared = fs::read_link(entry.path()).is_ok_and(|path| {
            let path = path.as_os_str().as_bytes();
            mounts.iter().any(|mount| is_under(path, mount))
        });
        let opened = || procfs::opened(proc_root, &pid, entry.file_name().to_str()?);
        is_shared && opened().is_some_and(Opened::is_directory)
    })
}

/// Whether a process is the shell a person types at: a shell on a terminal whose parent is on
/// none, or on another (sshd, a multiplexer's server).
fn leads_a_terminal(process: &Process, all: &Processes) -> bool {
    process.terminal != 0
        && SHELLS.contains(&process.program())
        && all
            .get(&process.parent)
            .is_none_or(|parent| parent.terminal != process.terminal)
}

/// Whether a schedule started a process: a scheduler's daemon is among its ancestors, or it
/// runs in a service of the person's own on no terminal (a desktop's terminal is one too).
fn is_scheduled(process: &Process, all: &Processes) -> bool {
    if process.terminal == 0 && OWN_SERVICE.is_match(&process.cgroup) {
        return true;
    }
    std::iter::successors(Some(process), |process| all.get(&process.parent))
        .take(HOPS)
        .any(|process| SCHEDULERS.contains(&process.comm.as_str()))
}

/// The programs past their threshold; the spans are brought up to now for the next run.
fn judge(
    config: &Config,
    all: &Processes,
    asked: &BTreeMap<String, u64>,
    sizes: &HashSet<u32>,
    spans: &mut Spans,
    now: f64,
    uptime: f64,
) -> Vec<Found<Kind>> {
    let (low, high) = config.people;
    let people: BTreeMap<String, &Process> = all
        .values()
        .filter(|process| (low..=high).contains(&process.uid) && process.is_login())
        .map(|process| (process.key(), process))
        .collect();
    let found = |kind, process: &Process, reason| Found {
        kind,
        uid: process.uid,
        top: process.clone(),
        members: tree(all, process).into_iter().cloned().collect(),
        reason,
        count: 1,
    };
    let mut leftovers = Vec::new();
    let mut after = Spans::new();
    for (key, &count) in asked.iter().filter(|(_, count)| **count > ALLOWED) {
        let Some(process) = people.get(key) else {
            continue;
        };
        let fresh = |span: &&Span| now - span.last.map_or(0.0, Moment::seconds) <= GAP;
        let since = spans
            .get(key)
            .filter(fresh)
            .map_or(Moment::Exact(now), |span| span.since);
        let last = Some(Moment::Exact(now));
        after.insert(key.clone(), Span { since, last });
        let lasted = now - since.seconds();
        if lasted >= config.polling_seconds {
            let rate =
                float(i64::try_from(count * 60).unwrap_or(i64::MAX)) / sample::LENGTH.as_secs_f64();
            let reason = format!(
                "asked the scheduler the same {} times a minute for {} minutes",
                round(rate),
                truncate((lasted / 60.0).floor())
            );
            leftovers.push(found(Kind::Polling, process, reason));
        }
    }
    for (key, span) in &*spans {
        // Missed once: kept until the gap is too long.
        let forgiven = now - span.last.map_or(0.0, Moment::seconds) <= GAP;
        if !after.contains_key(key) && people.contains_key(key) && forgiven {
            after.insert(key.clone(), *span);
        }
    }
    *spans = after;
    let mut weighing: Vec<&Process> = people.values().copied().collect();
    weighing.retain(|process| sizes.contains(&process.pid));
    weighing.sort_by_key(|process| process.pid);
    for process in weighing {
        let started = ct_text::number::parse_int(&process.start).unwrap_or_default();
        let ran = uptime - float(started) / crate::forbidden::TICKS;
        if ran >= config.size_seconds && !is_scheduled(process, all) {
            let reason = format!("weighed a tree on shared storage for {} s", truncate(ran));
            leftovers.push(found(Kind::TreeSize, process, reason));
        }
    }
    leftovers
}

/// The seconds since the boot, by /proc/uptime.
fn uptime(proc_root: &Path) -> Result<f64, Failure> {
    let path = proc_root.join("uptime");
    let text = fs::read_to_string(&path).map_err(|error| Failure::file(&path, error))?;
    let first = words(&text)
        .first()
        .copied()
        .and_then(ct_text::number::parse_float);
    first.ok_or_else(|| Failure::file(&path, ErrorKind::InvalidData.into()))
}

/// One run: the series to publish. `kept` is the last textfile's, whose ends stand an hour.
pub(crate) fn run(
    config: &Config,
    kept: &Values,
    now: f64,
    proc_root: &Path,
) -> Result<Values, Failure> {
    let mut spans = load(&config.state);
    let asked = if config.polling == Mode::Off {
        BTreeMap::new()
    } else {
        sample::take(proc_root)?
    };
    let all = read(proc_root);
    let mut sizes = HashSet::new();
    if config.tree_size != Mode::Off {
        let shared = shared_mounts(proc_root, &config.filesystems)?;
        let weighs = |process: &&Process| {
            SIZE_PROGRAMS.contains(&process.program())
                && reads_shared(proc_root, process.pid, &shared)
        };
        sizes.extend(all.values().filter(weighs).map(|process| process.pid));
    }
    let uptime = uptime(proc_root)?;
    let mut counts: BTreeMap<Series, usize> = BTreeMap::new();
    let mut ended: Vec<Labels> = Vec::new();
    for one in judge(config, &all, &asked, &sizes, &mut spans, now, uptime) {
        let (user, mode) = (name_of(one.uid), config.mode(one.kind));
        let ends = mode == Mode::Enforce && !leads_a_terminal(&one.top, &all);
        if ends && end_login(RULE, &one, &user, proc_root) {
            spans.remove(&one.top.key());
            ended.push(labels(&one.kind, user, &one.top));
        } else {
            let series = series(SERIES, &one.kind, &user, &one.top, mode);
            *counts.entry(series).or_default() += 1;
        }
    }
    if let Err(error) = save(&config.state, &spans) {
        unsaved(RULE, &error);
    }
    let mut values = published(counts);
    values.extend(ended_series(RULE, &ended, kept, now));
    Ok(values)
}

/// Whether a stat is of one of Slurm's commands that ask the daemons something and exit.
fn asks_slurm(stat: &Stat<'_>) -> bool {
    const CLIENTS: [&str; 10] = [
        "squeue", "sinfo", "sacct", "sstat", "sprio", "sshare", "sdiag", "scontrol", "sacctmgr",
        "sreport",
    ];
    CLIENTS.contains(&stat.comm)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_mount_holds_its_own_paths_alone() {
        assert!(is_under(b"/data/x", b"/data"));
        assert!(is_under(b"/data", b"/data"));
        assert!(!is_under(b"/database", b"/data"));
        assert!(is_under(b"/x", b"/"));
    }
}
