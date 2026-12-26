//! What the ext4 journals and the NFS server's threads wait on, by their kernel stacks.
//!
//! Every write on a filesystem waits behind a waiting journal, on an NFS server each client's
//! too. A thread's stack says what it waits on by a function named in it; a waiting journal's
//! stack, and each holder's, is written to standard error too, to be read after the stall.

use std::collections::BTreeMap;
use std::collections::HashSet;
use std::fs;
use std::path::Path;
use std::sync::LazyLock;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::{output, procfs, signals};
use ct_text::number::{float_repr, round_to};
use ct_text::text::{strip, words};
use indexmap::IndexMap;
use regex::Regex;

use super::Report;
use crate::fixed;
use crate::host::{self, base, filled, name_of};

/// How often a run looks at the journal threads' stacks, and how far apart: a stall of a few
/// seconds is seen by some of them.
const LOOKS: u32 = 5;
const GAP: Duration = Duration::from_secs(1);
static JOURNAL: LazyLock<Regex> = LazyLock::new(|| fixed(r"^jbd2/(.+)-\d+$"));
/// A line of /proc/PID/stack: "[<0>] function+0x26d/0x280 [module]".
static FRAME: LazyLock<Regex> = LazyLock::new(|| fixed(r"^\s*(?:\[<[^>]*>\]\s*)?([^\s+]+)"));

/// What a stack waits on: a name for it, and the functions that say so.
type Waits = (&'static str, &'static [&'static str]);

/// The first that matches counts, the narrower wait first: a wait for writeback also sleeps in
/// `io_schedule`.
const JOURNAL_WAITS: [Waits; 4] = [
    (
        "data writeback",
        &[
            "folio_wait_writeback",
            "wait_on_page_writeback",
            "filemap_fdatawait",
            "journal_finish_inode_data_buffers",
        ],
    ),
    (OPEN_HANDLES, &["jbd2_journal_wait_updates"]),
    (
        "checkpoint",
        &["jbd2_log_do_checkpoint", "jbd2_cleanup_journal_tail"],
    ),
    (
        "the disk",
        &[
            "submit_bio_wait",
            "wait_on_buffer",
            "blkdev_issue_flush",
            "io_schedule",
            "bit_wait_io",
        ],
    ),
];
/// A commit waits until every open transaction ends: one task asleep in its own holds all writes.
const OPEN_HANDLES: &str = "open handles";
const FOR_THE_JOURNAL: Waits = (
    "the journal",
    &[
        "wait_transaction_locked",
        "jbd2_log_wait_commit",
        "jbd2_log_wait_for_space",
        "jbd2_complete_transaction",
    ],
);
const NFSD_WAITS: [Waits; 5] = [
    FOR_THE_JOURNAL,
    ("the dirty limit", &["balance_dirty_pages"]),
    (
        "data writeback",
        &[
            "folio_wait_writeback",
            "wait_on_page_writeback",
            "filemap_fdatawait",
        ],
    ),
    (
        "a lock",
        &[
            "rwsem_down_write_slowpath",
            "rwsem_down_read_slowpath",
            "mutex_lock_slowpath",
        ],
    ),
    (
        "the disk",
        &[
            "submit_bio_wait",
            "wait_on_buffer",
            "io_schedule",
            "bit_wait_io",
        ],
    ),
];
/// Functions of ext4 and jbd2 that run inside an open transaction (Linux 6.8).
const HOLDS: Waits = (
    "held",
    &[
        "ext4_mb_new_blocks",
        "ext4_free_blocks",
        "ext4_ext_remove_space",
        "ext4_ext_truncate",
        "ext4_ext_insert_extent",
        "ext4_new_inode",
        "ext4_free_inode",
        "ext4_add_entry",
        "ext4_delete_entry",
        "ext4_orphan_add",
        "ext4_orphan_del",
        "ext4_reserve_inode_write",
        "ext4_mark_inode_dirty",
        "jbd2_journal_get_write_access",
        "jbd2_journal_get_create_access",
    ],
);

/// The functions of a kernel stack, innermost first.
struct Stack(Vec<String>);

impl Stack {
    fn read(task: &Path) -> Self {
        let text = procfs::read(&task.join("stack")).unwrap_or_default();
        let frame = |line: &str| Some(FRAME.captures(line)?.get(1)?.as_str().to_owned());
        Stack(filled(&text).into_iter().filter_map(frame).collect())
    }

    fn is_in(&self, waits: Waits) -> bool {
        let named = |frame: &String| waits.1.iter().any(|name| frame.contains(name));
        self.0.iter().any(named)
    }

    fn waits_on(&self, table: &[Waits]) -> &'static str {
        let found = table.iter().find(|waits| self.is_in(**waits));
        found.map_or("other", |(label, _)| label)
    }

    fn shown(&self, frames: usize) -> String {
        let shown: Vec<&str> = self.0.iter().take(frames).map(String::as_str).collect();
        shown.join("; ")
    }
}

/// Whether the task of a directory is in uninterruptible sleep.
fn is_blocked(task: &Path) -> bool {
    let stat = procfs::read(&task.join("stat")).unwrap_or_default();
    let after = stat
        .rsplit_once(')')
        .map_or(stat.as_str(), |(_, after)| after);
    words(after).first() == Some(&"D")
}

/// Who holds a transaction open, and where they are in it: each task, every thread, in
/// uninterruptible sleep whose stack is inside one and does not wait for the journal itself. A
/// stack does not say on which filesystem.
fn holders(proc_root: &Path) -> IndexMap<(String, String), Stack> {
    let mut out = IndexMap::new();
    for pid in host::pids(proc_root) {
        let own = proc_root.join(pid.to_string());
        // A process gone meanwhile has no tasks.
        let tasks = fs::read_dir(own.join("task")).into_iter().flatten();
        for task in tasks.filter_map(Result::ok).map(|task| task.path()) {
            if !is_blocked(&task) {
                continue;
            }
            let stack = Stack::read(&task);
            if stack.is_in(FOR_THE_JOURNAL) || !stack.is_in(HOLDS) {
                continue;
            }
            let status = procfs::read(&task.join("status")).unwrap_or_default();
            let comm = host::of(proc_root, pid, "comm").unwrap_or_default();
            // A kernel worker's name carries its number: kworker/u96:3+flush-8:16.
            let command = strip(&comm).split('/').next().unwrap_or_default();
            if let Some(uid) = procfs::uid(&status).filter(|_| !command.is_empty()) {
                out.entry((name_of(uid), command.to_owned()))
                    .or_insert(stack);
            }
        }
    }
    out
}

/// Where a device (the kernel's name: sdb1, dm-0) is mounted, or "". By its device number, as a
/// mount's source names an LVM volume or a crypt device by its /dev/mapper name, never dm-N; by
/// the source's name where the number is not listed.
fn mount_of(proc_root: &Path, device: &str) -> String {
    let read = |name| procfs::read(&proc_root.join(name)).unwrap_or_default();
    let partitions = read("partitions");
    let number =
        filled(&partitions)
            .into_iter()
            .rev()
            .find_map(|line| match words(line).as_slice() {
                [major, minor, _, name] if *name == device && ct_text::text::all_digits(major) => {
                    Some(format!("{major}:{minor}"))
                }
                _ => None,
            });
    let mounts = read("self/mountinfo");
    let place = |line: &str| {
        let (before, after) = line.split_once(" - ").unwrap_or((line, ""));
        let fields = words(before);
        let [_, _, own, _, place, ..] = fields.as_slice() else {
            return None;
        };
        let source = words(after).get(1).copied();
        let same =
            number.as_deref() == Some(own) || source.is_some_and(|source| base(source) == device);
        same.then(|| (*place).to_owned())
    };
    filled(&mounts)
        .into_iter()
        .find_map(place)
        .unwrap_or_default()
}

/// What each journal thread waited on and who held one open, as the share of this run's looks;
/// what each blocked NFS server thread waits on. An idle or running journal has no series.
pub(super) fn report(proc_root: &Path, report: &mut Report) -> Result<(), Failure> {
    let pids = procfs::pids(proc_root).map_err(|error| Failure::file(proc_root, error))?;
    let named = |pid: u32| {
        let comm = host::of(proc_root, pid, "comm").filter(|comm| !comm.is_empty())?;
        Some((pid, strip(&comm).to_owned()))
    };
    let names: Vec<(u32, String)> = pids.into_iter().filter_map(named).collect();
    let journals: Vec<(u32, String)> = names
        .iter()
        .filter_map(|(pid, comm)| Some((*pid, JOURNAL.captures(comm)?.get(1)?.as_str().to_owned())))
        .collect();
    let mut waits: BTreeMap<(String, &str), u32> = BTreeMap::new();
    let mut held_by: BTreeMap<(String, String), u32> = BTreeMap::new();
    let mut said: HashSet<(String, String)> = HashSet::new();
    for look in 0..if journals.is_empty() { 0 } else { LOOKS } {
        if look > 0 {
            signals::sleep(GAP)?;
        }
        let mut open_handles = false;
        for (pid, device) in &journals {
            // One whose stack cannot be read (not root, or it runs) is not waiting, and one
            // asleep in kjournald2 itself has nothing to commit.
            let stack = Stack::read(&proc_root.join(pid.to_string()));
            if stack.0.first().is_none_or(|frame| frame == "kjournald2") {
                continue;
            }
            let label = stack.waits_on(&JOURNAL_WAITS);
            *waits.entry((device.clone(), label)).or_default() += 1;
            open_handles |= label == OPEN_HANDLES;
            if said.insert((device.clone(), label.to_owned())) {
                output::say(&format!(
                    "jbd2/{device} waits on {label}: {}",
                    stack.shown(12)
                ));
            }
        }
        if !open_handles {
            continue;
        }
        for (who, stack) in holders(proc_root) {
            if said.insert(who.clone()) {
                let (user, command) = &who;
                output::say(&format!(
                    "{user} {command} in an open transaction: {}",
                    stack.shown(16)
                ));
            }
            *held_by.entry(who).or_default() += 1;
        }
    }
    let share = |count: u32| float_repr(round_to(f64::from(count) / f64::from(LOOKS), 3));
    for ((user, command), count) in held_by {
        let labels = [("user", user.as_str()), ("process", &command)];
        report.put("host_evidence_journal_holder_ratio", &labels, share(count));
    }
    for ((device, label), count) in waits {
        let mount = mount_of(proc_root, &device);
        let labels = [
            ("device", device.as_str()),
            ("mountpoint", &mount),
            ("waits_on", label),
        ];
        report.put("host_evidence_journal_wait_ratio", &labels, share(count));
    }
    let mut blocked: BTreeMap<&str, u32> = BTreeMap::new();
    for (pid, _) in names.iter().filter(|(_, comm)| comm == "nfsd") {
        let own = proc_root.join(pid.to_string());
        if is_blocked(&own) {
            *blocked
                .entry(Stack::read(&own).waits_on(&NFSD_WAITS))
                .or_default() += 1;
        }
    }
    for (label, count) in blocked {
        report.put("host_evidence_nfsd_blocked", &[("waits_on", label)], count);
    }
    Ok(())
}
