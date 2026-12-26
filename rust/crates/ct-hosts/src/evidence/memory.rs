//! The memory people hold on the host, in their logins and their jobs, and the limits of it.
//!
//! What counts is what the kernel cannot drop: anonymous and shared memory and its own memory
//! charged to them, the reclaimable slab left out. The page cache is left out too: the kernel
//! frees it before anyone is killed.

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};

use ct_slurm::cgroup::{job_dirs, job_path, owner};
use ct_sys::procfs;
use ct_text::number::{float, parse_float, parse_int};
use ct_text::text::{all_digits, lines, strip, words};

use super::Report;
use super::config::Config;
use crate::forbidden::{Labels, Values, ended_series};
use crate::host::{self, name_of};

/// The rule a kill at the login memory limit is published under, and its count's series.
const LOGIN_RULE: &str = "login-limits";
const KILLS: &str = "host_evidence_user_oom_kills";
/// The parts the kernel's own memory is of, before memory.stat summed them (Linux 5.18).
const KERNEL_PARTS: [&str; 5] = [
    "kernel_stack",
    "pagetables",
    "percpu",
    "vmalloc",
    "slab_unreclaimable",
];

/// The numbers of a file of "name number" lines.
fn numbers(text: &str) -> HashMap<&str, i64> {
    lines(text)
        .into_iter()
        .filter_map(|line| match words(line).as_slice() {
            [name, value, ..] if all_digits(value) => Some((*name, parse_int(value)?)),
            _ => None,
        })
        .collect()
}

/// A limit's number; None for "max" and for a file that is not there.
fn limit(path: &Path) -> Option<i64> {
    let text = procfs::read(path)?;
    let limit = strip(&text);
    parse_int(limit).filter(|_| all_digits(limit))
}

/// The bytes of a cgroup the kernel cannot drop; None without a memory.stat of cgroup v2.
fn held(cgroup: &Path) -> Option<i64> {
    let text = procfs::read(&cgroup.join("memory.stat"))?;
    let count = numbers(&text);
    let of = |name: &str| count.get(name).copied().unwrap_or(0);
    let own = count.get("anon")?.checked_add(*count.get("shmem")?)?;
    let kernel = match count.get("kernel") {
        Some(kernel) => kernel.checked_sub(of("slab_reclaimable"))?,
        None => KERNEL_PARTS.iter().map(|part| of(part)).sum(),
    };
    // Huge pages stand there where the hierarchy counts them.
    let beside = of("sock").checked_add(of("hugetlb"))?;
    own.checked_add(kernel.max(0))?.checked_add(beside)
}

/// Each user-UID.slice: whose it is, and its directory, by the slice's name.
fn user_slices(root: &Path) -> Vec<(String, PathBuf)> {
    let base = root.join("user.slice");
    let Ok(entries) = fs::read_dir(&base) else {
        return Vec::new();
    };
    let mut names: Vec<String> = entries
        .filter_map(Result::ok)
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    names
        .into_iter()
        .filter_map(|name| {
            let uid = name.strip_prefix("user-")?.strip_suffix(".slice")?;
            let uid = parse_int(uid).filter(|_| all_digits(uid))?;
            Some((name_of(uid), base.join(name)))
        })
        .collect()
}

/// What the host holds outside its Slurm jobs that the kernel cannot drop: all that is not
/// available less what every job's cgroup holds, read in one run. None without Slurm's job
/// scope, the counts of meminfo, or a job's memory.stat of cgroup v2.
fn outside_jobs(proc_root: &Path, cgroup_root: &Path) -> Option<i64> {
    let jobs = job_dirs(cgroup_root)?;
    let text = procfs::read(&proc_root.join("meminfo")).unwrap_or_default();
    let of = |name: &str| {
        let mut found = lines(&text)
            .into_iter()
            .filter_map(|line| line.split_once(':'));
        let value = words(found.rfind(|(own, _)| *own == name)?.1);
        let number = value.first().filter(|number| all_digits(number))?;
        let unit = if value.get(1..) == Some(&["kB"]) {
            1024
        } else {
            1
        };
        parse_int(number)?.checked_mul(unit)
    };
    let used = of("MemTotal")?.checked_sub(of("MemAvailable")?)?;
    let mut total: i64 = 0;
    for path in jobs {
        let directory = cgroup_root.join(path.trim_start_matches('/'));
        match held(&directory) {
            Some(size) => total = total.checked_add(size)?,
            None if directory.is_dir() => return None,
            // A job that ended meanwhile holds nothing any more.
            None => {}
        }
    }
    Some(used.checked_sub(total)?.max(0))
}

/// What the jobs here hold by user, each job's cgroup counted once and given to the user its
/// processes run as.
fn of_jobs(proc_root: &Path, cgroup_root: &Path) -> BTreeMap<String, i64> {
    let mut uids: BTreeMap<String, Vec<u32>> = BTreeMap::new();
    for pid in host::pids(proc_root) {
        let read = |file| host::of(proc_root, pid, file);
        let Some(path) = read("cgroup").and_then(|cgroup| job_path(&cgroup)) else {
            continue;
        };
        let uid = read("status").and_then(|status| procfs::uid(&status));
        if let Some(uid) = uid.and_then(|uid| u32::try_from(uid).ok()) {
            uids.entry(path).or_default().push(uid);
        }
    }
    let mut out: BTreeMap<String, i64> = BTreeMap::new();
    for (path, uids) in uids {
        if let Some(size) = held(&cgroup_root.join(path.trim_start_matches('/'))) {
            let sum = out.entry(name_of(owner(&uids).into())).or_default();
            *sum = sum.saturating_add(size);
        }
    }
    out
}

pub(super) fn report(config: &Config, kept: &Values, now: f64, report: &mut Report) {
    let (proc_root, cgroup_root) = (Path::new(&config.proc_root), Path::new(&config.cgroup_root));
    let slices = user_slices(cgroup_root);
    let everyone = limit(&cgroup_root.join("user.slice/memory.max"));
    if let Some(limit) = everyone {
        report.put("host_evidence_people_memory_max_bytes", &[], limit);
    }
    let mut kills: BTreeMap<&str, i64> = BTreeMap::new();
    let mut limited: BTreeMap<&str, bool> = BTreeMap::new();
    for (user, path) in &slices {
        let own = limit(&path.join("memory.max"));
        if let Some(own) = own {
            report.put(
                "host_evidence_user_memory_max_bytes",
                &[("user", user)],
                own,
            );
        }
        *limited.entry(user).or_default() |= own.is_some() || everyone.is_some();
        let events = procfs::read(&path.join("memory.events")).unwrap_or_default();
        if let Some(count) = numbers(&events).get("oom_kill") {
            report.put(KILLS, &[("user", user)], count);
            kills.insert(user, *count);
        }
    }
    // Only where the logins have a limit, a person's own or everyone's together: elsewhere a
    // kill is the host's own OOM killer's.
    kills.retain(|user, _| limited.get(user).copied().unwrap_or(false));
    report
        .0
        .extend(ended_series(LOGIN_RULE, &killed(&kills, kept), kept, now));
    if let Some(bytes) = outside_jobs(proc_root, cgroup_root) {
        report.put("host_evidence_memory_outside_jobs_bytes", &[], bytes);
    }
    let mut held_by = |user: &str, source: &str, bytes: i64| {
        let labels = [("user", user), ("source", source)];
        report.put("host_evidence_user_memory_bytes", &labels, bytes);
    };
    for (user, path) in &slices {
        if let Some(bytes) = held(path) {
            held_by(user, "login", bytes);
        }
    }
    for (user, bytes) in of_jobs(proc_root, cgroup_root) {
        held_by(&user, "job", bytes);
    }
}

/// Each person whose count of kills grew since the last run's textfile. Nothing on a first run
/// (no textfile): it cannot tell a kill of now from one before. A slice new since then counts
/// from zero.
fn killed(kills: &BTreeMap<&str, i64>, kept: &Values) -> Vec<Labels> {
    if kept.is_empty() {
        return Vec::new();
    }
    let before = |user: &str| {
        let mut own = kept.iter().filter(|(series, _)| series.name == KILLS);
        let last = own.rfind(|(series, _)| {
            series
                .labels
                .iter()
                .any(|(key, value)| key == "user" && value == user)
        });
        last.and_then(|(_, count)| parse_float(count))
            .unwrap_or(0.0)
    };
    kills
        .iter()
        .filter(|(user, count)| float(**count) > before(user))
        .map(|(user, _)| vec![("user", (*user).to_owned())])
        .collect()
}
