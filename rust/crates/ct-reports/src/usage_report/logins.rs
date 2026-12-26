//! The login processes of this host, as the rules on a disk and on a filesystem see them: which of
//! a person's did how much there, and the end of one.
//!
//! The kernel counts no I/O of a process by its disk. So one counts only with a file on the
//! filesystem, against what the person's slice moved on the disk under it, from one sample to the
//! next.

use std::collections::BTreeSet;
use std::path::Path;

use ct_hosts::login_procs::{self, Before};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_usage::io_report::{Person, Process};
use nix::unistd::User;

use super::kept::Kept;
use super::{Reports, joined, journal};
use crate::fs_rule::{self, Host};
use ct_site::enforcement::Mode;
use ct_sys::output;

const PROC: &str = "/proc";
const SYS: &str = "/sys";
const CGROUPS: &str = "/sys/fs/cgroup";

/// The number of an account of this host.
pub(super) fn uid_of(user: &str) -> Option<i64> {
    let found = User::from_name(user).ok().flatten()?;
    Some(i64::from(found.uid.as_raw()))
}

/// Ends a person's login process; whether it is gone, or why it was not ended.
pub(super) fn end(key: &str, uid: i64) -> Result<bool, String> {
    login_procs::end(key, uid, Path::new(PROC)).map_err(|why| why.to_string())
}

/// A sample as the state keeps it.
fn read(before: &Json) -> Option<Before> {
    let Json::Map(_) = before else {
        return None;
    };
    let bytes = before.get("bytes").as_map().into_iter().flat_map(Map::iter);
    Some(Before {
        bytes: bytes
            .map(|(key, bytes)| (key.to_string(), bytes.as_int()))
            .collect(),
        slice: before.get("slice").as_int(),
    })
}

fn write(before: &Before) -> Json {
    let bytes = before.bytes.iter();
    let bytes = bytes.map(|(key, bytes)| (key.as_str(), bytes.map_or(Json::Null, Json::from)));
    object([
        ("bytes", Json::Map(bytes.collect())),
        ("slice", before.slice.map_or(Json::Null, Json::from)),
    ])
}

/// Names the login processes behind the logins on this host (its name among Prometheus' series;
/// "" names none) of each person: a login's I/O is counted by process only here, from one run to
/// the next, so one first seen has no figure until then. An account this host does not know, and a
/// mount on no disk of it, name none.
pub(super) fn name(people: &mut [Person], here: &str, kept: &mut Map) {
    let mut seen: BTreeSet<String> = BTreeSet::new();
    let concerned = |person: &&mut Person| person.now || person.held > 0.0;
    for person in people.iter_mut().filter(concerned) {
        let key = format!("{} {}", person.user, person.mount);
        let is_here = person.logins.iter().any(|(host, _)| host == here);
        if here.is_empty() || !is_here || seen.contains(&key) {
            continue;
        }
        let on = login_procs::devices(Path::new(&person.mount), Path::new(SYS));
        let (Some(uid), Some((device, disk))) = (uid_of(&person.user), on) else {
            continue;
        };
        let now = login_procs::sample(uid, Path::new(PROC), Some(device));
        let slice = login_procs::slice_bytes(uid, Path::new(CGROUPS), Some(&disk));
        let before = kept.get(&key).and_then(read);
        let named = before.map(|before| login_procs::named(&now, slice, &before));
        person.processes = named
            .unwrap_or_default()
            .into_iter()
            .map(|named| Process {
                host: here.to_owned(),
                key: named.key,
                pid: named.pid.into(),
                comm: named.comm,
                part: named.part,
                measured: named.measured,
            })
            .collect();
        kept.insert(key.as_str(), write(&login_procs::remember(&now, slice)));
        seen.insert(key);
    }
    kept.retain(|key, _| seen.contains(key));
}

impl Reports<'_> {
    /// The rule on a filesystem: what it did, or would do, is in the journal.
    pub(super) fn fs(&self) -> Result<(), Failure> {
        let rule = self.config.fs;
        if rule.jobs == Mode::Off && rule.logins == Mode::Off {
            return Ok(());
        }
        let preview = self.asked.is_preview();
        let mut kept = Kept::beside(self, "fs.json");
        let mut here = Host {
            proc_root: Path::new(PROC),
        };
        let done = fs_rule::Run {
            rule,
            prometheus: &self.prometheus(),
            slurm: self.slurm,
            logins: &mut here,
            here: &self.config.io.login_host,
            preview,
            now: ct_sys::time::now(),
        }
        .act(&mut kept.state)?;
        for line in &done.lines {
            if preview {
                output::write(&format!("{line}\n"))?;
            } else {
                journal(line);
            }
        }
        if !preview {
            kept.save()?;
        }
        joined(&done.failures)
    }
}
