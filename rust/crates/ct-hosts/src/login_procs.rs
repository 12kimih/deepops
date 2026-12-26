//! A person's processes on this node outside Slurm jobs, how much storage I/O each did, and
//! ending one.
//!
//! The I/O rule charges a person's logins by their user slice's io.stat, per disk, and the
//! kernel keeps nothing finer by disk: /proc/PID/io counts a process's bytes on every disk
//! together. So which processes a login's I/O on one disk came from is an estimate, held to
//! what is known of that disk: only a process that works in a directory on the mount, or has a
//! file of it open, can be named; the whole is the slice's bytes on that disk; and a process
//! weighs its own bytes, at most the slice's there. A part is measured only where every figure
//! behind it was read; one unread figure leaves the person's parts unmeasured: they are still
//! said, and no process is ended by them.
//!
//! What a login session stands on is never ended: the leader of a session on a terminal, the
//! programs of [`NEVER`], and an editor's server, known by the path of its program.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use ct_slurm::cgroup::{Place, classify};
use ct_sys::mounts::Mounts;
use ct_sys::{accounts, blockdev, procfs};
use ct_text::number::{float, parse_int};
use ct_text::text::{all_digits, glob_matches, lines, words};
use nix::sys::stat::major;

use crate::forbidden::{self, Judged, Refusal, Stat};
use crate::host::{self, base, home_of, name_of};

/// The programs a login session stands on, by the process's name, a name or a shell pattern:
/// code-* is the VS Code CLI that runs its server.
const NEVER: [&str; 10] = [
    "sshd",
    "sshd-session",
    "systemd",
    "(sd-pam)",
    "login",
    "tmux: server",
    "tmux: client",
    "screen",
    "mosh-server",
    "code-*",
];
/// Where in a user's home an editor's server is installed, and its program there.
// BUG(port): the rule of what is left behind knows four more (`leftovers::editors`). The server
// of one of these is ended here by its I/O, as any program.
const EDITORS: [&str; 2] = [".vscode-server", ".vscode-server-insiders"];
const EDITOR: &str = "node";

/// A process in a user's slice and in no Slurm job.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Process {
    /// "pid:start", so a number used again is another process.
    pub key: String,
    pub pid: u32,
    pub uid: i64,
    /// Whose slice it is in.
    pub slice_uid: i64,
    pub comm: String,
    /// What it had the storage layer read and write; None where it cannot be read, never 0.
    pub bytes: Option<i64>,
    /// Never ended.
    pub keep: bool,
    /// Whether only its exit status is left.
    pub ended: bool,
}

/// The process of a number; None when it is gone, in a Slurm job or in no user's slice.
pub fn describe(proc_root: &Path, pid: u32) -> Option<Process> {
    let read = |file| host::of(proc_root, pid, file);
    let (cgroup, stat, status) = (read("cgroup")?, read("stat")?, read("status")?);
    let slice_uid = parse_int(host::slice_of(&cgroup)?)?;
    if classify(&cgroup) != Place::Outside {
        return None;
    }
    let stat = Stat::new(&stat)?;
    let io = read("io").unwrap_or_default();
    let uid = procfs::uid(&status)?;
    let bytes = if procfs::lines(&io).any(|line| line.contains(':')) {
        let of = |name| procfs::field(&io, name).and_then(parse_int);
        Some(of("read_bytes")?.checked_add(of("write_bytes")?)?)
    } else {
        None
    };
    let own = proc_root.join(pid.to_string());
    if bytes.is_none() && !own.is_dir() {
        return None;
    }
    let leads = stat.field(Stat::SESSION) == Some(pid.to_string().as_str())
        && stat.field(Stat::TERMINAL) != Some("0");
    let kept = NEVER.iter().any(|name| glob_matches(stat.comm, name));
    Some(Process {
        key: format!("{pid}:{}", stat.start()),
        pid,
        uid,
        slice_uid,
        comm: stat.comm.to_owned(),
        bytes,
        keep: kept || leads || is_editor(&own, uid),
        ended: stat.state() == "Z",
    })
}

/// Whether a process is an editor's server. One whose program cannot be read is judged as any
/// other; an editor's program of an account whose home the host cannot tell may be one.
fn is_editor(process: &Path, uid: i64) -> bool {
    let exe = procfs::link(&process.join("exe")).unwrap_or_default();
    let exe = exe.strip_suffix(" (deleted)").unwrap_or(&exe);
    let may_be = || {
        accounts::is_unnamed(&name_of(uid))
            || home_of(uid).is_some_and(|home| accounts::in_home(exe, &home, &EDITORS))
    };
    base(exe) == EDITOR && may_be()
}

/// The device of the filesystem a path is on, by this process's mount table: a stat would wait
/// for a server that does not answer.
pub fn device_of(path: &Path) -> Option<u64> {
    let path = host::normal(path.to_str()?);
    Mounts::of(Path::new("/proc"), "self").above(&path)
}

/// The device of a mount's filesystem as [`device_of`] names it, and the whole disk under it as
/// a cgroup's io.stat does ("MAJ:MIN"); None for a mount on no block device of this host.
pub fn devices(mount: &Path, sys: &Path) -> Option<(u64, String)> {
    let device = device_of(mount).filter(|device| major(*device) != 0)?;
    Some((device, blockdev::whole_disk_of(mount, sys)?))
}

/// Whether a process works in a directory on a device or has a file of it open now. False when
/// its files cannot be read. None is followed, as one may be on a filesystem that never answers.
pub fn has_file_on(proc_root: &Path, pid: u32, device: u64) -> bool {
    let pid = pid.to_string();
    let own = proc_root.join(&pid);
    let (Ok(open), Some(cwd)) = (fs::read_dir(own.join("fd")), procfs::link(&own.join("cwd")))
    else {
        return false;
    };
    let table = Mounts::of(proc_root, &pid);
    let on = |entry: fs::DirEntry| {
        // None for one closed meanwhile.
        let opened = procfs::opened(proc_root, &pid, entry.file_name().to_str()?)?;
        table.device(opened.mount)
    };
    let mut open = open.filter_map(Result::ok).filter_map(on);
    table.above(&cwd) == Some(device) || open.any(|own| own == device)
}

/// A login process at a sample.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sampled {
    pub pid: u32,
    pub comm: String,
    pub bytes: Option<i64>,
    pub keep: bool,
    /// Whether it holds a file on the mount looked at; None where none was.
    pub on: Option<bool>,
}

/// A person's login processes now, by key; with a device, whether each holds a file there.
pub fn sample(uid: i64, proc_root: &Path, device: Option<u64>) -> BTreeMap<String, Sampled> {
    let of = |pid| {
        let process = describe(proc_root, pid)?;
        let own = process.uid == uid && process.slice_uid == uid && !process.ended;
        own.then(|| {
            let sampled = Sampled {
                pid,
                comm: process.comm,
                bytes: process.bytes,
                keep: process.keep,
                on: device.map(|device| has_file_on(proc_root, pid, device)),
            };
            (process.key, sampled)
        })
    };
    host::pids(proc_root).into_iter().filter_map(of).collect()
}

/// What a later [`named`] needs of a sample.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Before {
    /// Each process's bytes then, None for one unread.
    pub bytes: BTreeMap<String, Option<i64>>,
    /// The slice's.
    pub slice: Option<i64>,
}

pub fn remember(now: &BTreeMap<String, Sampled>, slice: Option<i64>) -> Before {
    let bytes = now
        .iter()
        .map(|(key, process)| (key.clone(), process.bytes));
    Before {
        bytes: bytes.collect(),
        slice,
    }
}

/// A process that may be ended, and its part of what the person's logins moved.
#[derive(Debug, Clone, PartialEq)]
pub struct Named {
    pub key: String,
    pub pid: u32,
    pub comm: String,
    pub part: f64,
    /// Whether every figure behind the parts was read.
    pub measured: bool,
}

/// The processes of a sample that may be ended, each with its part of what the logins moved
/// since the one before, the largest first. The whole is the more of what the processes on the
/// mount moved and what the slice did, so I/O of processes that ended since is no one's; where
/// the slice moved nothing nobody is named. A process started since has no figure yet.
pub fn named(now: &BTreeMap<String, Sampled>, slice: Option<i64>, before: &Before) -> Vec<Named> {
    let on: Vec<_> = now
        .iter()
        .filter(|(_, process)| process.on.unwrap_or(true))
        .collect();
    let known = |key: &str| before.bytes.get(key).is_none_or(Option::is_some);
    let moved = slice
        .zip(before.slice)
        .map(|(now, before)| now.saturating_sub(before));
    let read = |(key, process): &(&String, &Sampled)| process.bytes.is_some() && known(key);
    let measured = moved.is_some() && on.iter().all(read);
    if moved.is_some_and(|moved| moved <= 0) {
        return Vec::new();
    }
    let deltas: Vec<(&String, &Sampled, i64)> = on
        .into_iter()
        .filter_map(|(key, process)| {
            let delta = process.bytes?.saturating_sub((*before.bytes.get(key)?)?);
            let delta = moved.map_or(delta, |moved| delta.min(moved));
            (delta > 0).then_some((key, process, delta))
        })
        .collect();
    let whole: i64 = deltas.iter().map(|(_, _, delta)| delta).sum();
    let whole = whole.max(moved.unwrap_or(whole));
    let mut rows: Vec<Named> = deltas
        .into_iter()
        .filter(|(_, process, _)| !process.keep)
        .map(|(key, process, delta)| Named {
            key: key.clone(),
            pid: process.pid,
            comm: process.comm.clone(),
            part: float(delta) / float(whole),
            measured,
        })
        .collect();
    rows.sort_by(|a, b| b.part.total_cmp(&a.part).then(a.pid.cmp(&b.pid)));
    rows
}

/// The bytes a person's user slice read and wrote on a disk ("MAJ:MIN"; on every disk without
/// one), 0 on one it never touched; None where it has no io.stat.
pub fn slice_bytes(uid: i64, cgroup_root: &Path, disk: Option<&str>) -> Option<i64> {
    let slice = cgroup_root
        .join("user.slice")
        .join(format!("user-{uid}.slice"));
    let stat = procfs::read(&slice.join("io.stat"))?;
    let mut total: i64 = 0;
    for line in lines(&stat) {
        let words = words(line);
        let Some((own, values)) = words.split_first() else {
            continue;
        };
        if disk.is_some_and(|disk| disk != *own) {
            continue;
        }
        for name in ["rbytes", "wbytes"] {
            let mut pairs = values.iter().filter_map(|pair| pair.split_once('='));
            let value = pairs.rfind(|(own, _)| *own == name).map(|(_, value)| value);
            let bytes = value.filter(|value| all_digits(value)).and_then(parse_int);
            total = total.checked_add(bytes.unwrap_or(0))?;
        }
    }
    Some(total)
}

/// Why a process was not ended.
#[derive(Debug, thiserror::Error)]
#[error("{0}")]
pub struct NotEnded(String);

/// Ends a person's login process, by its key; whether it is gone. It is signalled only while it
/// is still that process, that person's, a login process and none of the kept ones.
pub fn end(key: &str, uid: i64, proc_root: &Path) -> Result<bool, NotEnded> {
    let (pid, start) = key.split_once(':').unwrap_or((key, ""));
    let Ok(pid) = pid.parse() else {
        return Err(NotEnded(format!("{key} is no process")));
    };
    let judge = || {
        let process = describe(proc_root, pid);
        let may = |own: &Process| own.uid == uid && own.slice_uid == uid && !own.keep;
        if process.as_ref().is_some_and(may) {
            return Ok(());
        }
        Err(Refusal::Spared(format!(
            "process {pid} is not a login process of uid {uid} that may be ended"
        )))
    };
    let ended = forbidden::end(Judged { pid, start }, proc_root, judge);
    ended.map_err(|why| NotEnded(why.to_string()))
}
