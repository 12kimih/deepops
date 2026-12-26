//! One run of the rule: judged, acted on by each kind's mode, remembered and published.

use std::collections::BTreeMap;
use std::path::Path;

use ct_prom::textfile::Series;
use ct_site::enforcement::Mode;
use ct_sys::exits::Failure;
use ct_sys::kept::Leave;
use ct_sys::{output, procfs};

use super::judge::{Found, judge};
use super::processes::{Process, is_login, read};
use super::sessions::present;
use super::state::{Moment, State};
use super::{Config, Kind, RULE};
use crate::forbidden::{self, Item, Labels, Refusal, Values, ended_series, nudge};
use crate::host::{self, name_of};
use crate::os_words;

const SERIES: &str = "host_evidence_login_leftover_processes";
const STUCK: &str = "host_evidence_login_stuck_processes";

fn log(line: &str) {
    output::say(&format!("host-evidence: {line}"));
}

/// Whether a zombie's parent may be asked to reap: a person's process, never PID 1 or a systemd
/// manager.
fn reapable(parent: &Process, (low, high): (i64, i64)) -> bool {
    parent.pid != 1
        && (low..=high).contains(&parent.uid)
        && parent.comm != "systemd"
        && !parent.is_managed()
}

/// One run: the series to publish. `kept` is the last textfile's, whose ends stand an hour.
pub(crate) fn run(
    config: &Config,
    kept: &Values,
    now: f64,
    proc_root: &Path,
) -> Result<Values, Failure> {
    let (mut state, leave) = State::load(&config.state)?;
    let all = read(proc_root);
    let here = present(&config.loginctl);
    let mut found = judge(config, &all, here.as_ref(), &mut state, now);
    found.retain(|one| one.kind == Kind::Stuck || config.mode(one.kind) != Mode::Off);
    let acts = |one: &Found| {
        !matches!(one.kind, Kind::Zombie | Kind::Stuck) && config.mode(one.kind) == Mode::Enforce
    };
    // A person who logged in meanwhile is there again: the kinds of absence wait.
    let again = if found.iter().any(|one| acts(one) && one.kind.is_absence()) {
        present(&config.loginctl)
    } else {
        Some(std::collections::BTreeSet::new())
    };
    let mut still = BTreeMap::new();
    let mut counts: BTreeMap<Series, usize> = BTreeMap::new();
    let mut ended: Vec<Labels> = Vec::new();
    for one in &found {
        let Found {
            kind, top, reason, ..
        } = one;
        let (user, mode) = (name_of(one.uid), config.mode(*kind));
        let mark = format!("{kind} {}", top.key());
        let told = state.told.get(&mark).copied();
        let first = told.is_none();
        still.insert(mark, told.unwrap_or(Moment::Exact(now)));
        let named = format!("{} (pid {}) of {user}", top.comm, top.pid);
        if *kind == Kind::Stuck {
            let series = Series::new(STUCK, &[("user", &user), ("process", &top.comm)]);
            *counts.entry(series).or_default() += 1;
            if first {
                log(&format!("{RULE}: stuck: {named}: {reason}; not acted on"));
            }
            continue;
        }
        let absent = !kind.is_absence()
            || again
                .as_ref()
                .is_some_and(|again| !again.contains(&one.uid));
        let mut done = false;
        if acts(one) && absent {
            done = end_login(RULE, one, &user, proc_root);
        } else if *kind == Kind::Zombie && mode == Mode::Enforce && reapable(top, config.people) {
            if nudge(top.judged(), proc_root) && first {
                log(&format!("{RULE}: zombie: SIGCHLD to {named}: {reason}"));
            }
        } else if first {
            let would = match kind {
                Kind::Zombie if !reapable(top, config.people) => "left to",
                Kind::Zombie => "would send SIGCHLD to",
                _ => "would end",
            };
            log(&format!(
                "{RULE}: {kind}: {would} {named} ({mode}): {reason}"
            ));
        }
        if done {
            ended.push(labels(kind, user, top));
        } else {
            *counts
                .entry(series(SERIES, kind, &user, top, mode))
                .or_default() += one.count;
        }
    }
    state.told = still;
    if leave == Leave::Write
        && let Err(error) = state.save(&config.state)
    {
        unsaved(RULE, &error);
    }
    let mut values = published(counts);
    values.extend(ended_series(RULE, &ended, kept, now));
    Ok(values)
}

/// Says that a run remembers nothing: its spans start again at the next.
pub(crate) fn unsaved(rule: &str, error: &Failure) {
    log(&format!("{rule}: {}", os_words(error)));
}

pub(crate) fn published(counts: BTreeMap<Series, usize>) -> Values {
    counts
        .into_iter()
        .map(|(series, count)| (series, count.to_string()))
        .collect()
}

/// The labels of an end of a login rule.
pub(crate) fn labels(kind: &impl ToString, user: String, top: &Process) -> Labels {
    vec![
        ("user", user),
        ("kind", kind.to_string()),
        ("process", top.comm.clone()),
    ]
}

/// The series of what a login rule found and did not end.
pub(crate) fn series(
    name: &str,
    kind: &impl ToString,
    user: &str,
    top: &Process,
    mode: Mode,
) -> Series {
    let labels = [
        ("user", user),
        ("kind", &kind.to_string()),
        ("process", &top.comm),
        ("mode", &mode.to_string()),
    ];
    Series::new(name, &labels)
}

/// Ends the processes of a finding, the children first, each judged again (still that process,
/// that owner's, in their user slice and in no job); whether every one is gone.
pub(crate) fn end_login<K: ToString>(
    rule: &str,
    one: &Found<K>,
    user: &str,
    proc_root: &Path,
) -> bool {
    let kind = one.kind.to_string();
    // Whose login has ended is on the site's list by number: the directory may know it no more.
    let listed = kind == Kind::Former.to_string();
    let items = one.members.iter().rev().map(|process| Item {
        user: user.to_owned(),
        listed,
        what: format!(
            "{kind}: {} (pid {}), {}",
            process.comm, process.pid, one.reason
        ),
        thing: process,
    });
    let end_one = |process: &&Process| {
        let read = |file| host::of(proc_root, process.pid, file).unwrap_or_default();
        let judge = || {
            let (cgroup, status) = (read("cgroup"), read("status"));
            if procfs::uid(&status) == Some(process.uid) && is_login(&cgroup) {
                return Ok(());
            }
            let said = format!(
                "process {} is no longer {user}'s login process",
                process.pid
            );
            Err(Refusal::Spared(said))
        };
        forbidden::end(process.judged(), proc_root, judge)
    };
    let (_, left) = forbidden::act(Mode::Enforce, rule, items.collect(), end_one, log);
    left.is_empty()
}
