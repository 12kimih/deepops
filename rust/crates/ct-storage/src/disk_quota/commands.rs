//! The commands and files of a file system's quotas.

use std::fs;
use std::io;
use std::time::Duration;

use ct_sys::proc::{Call, Error as ProcError};
use ct_sys::signals;
use nix::errno::Errno;
use nix::sys::statvfs::statvfs;

use super::projects;
use crate::fault::Error;
use crate::names;

/// Seconds a command may take.
const TIMEOUT: u64 = 600;
/// quotacheck and `chattr -R` read every inode of a file system or tree: hours for hundreds of
/// millions of files, so they get a day, at a low CPU priority. No I/O priority: the block
/// layer's schedulers read only its class, and the idle one may never get a turn.
const SCAN_TIMEOUT: u64 = 86400;
const LOW: [&str; 3] = ["nice", "-n", "10"];

/// A command line of words that are known here and words that are not.
pub(super) fn argv<S: AsRef<str>>(words: &[S]) -> Vec<String> {
    words.iter().map(|word| word.as_ref().to_owned()).collect()
}

fn output(argv: &[String], seconds: u64, checked: bool) -> Result<String, Error> {
    let call = Call::new(argv.iter().cloned(), Duration::from_secs(seconds));
    answer(call, argv, seconds, checked)
}

fn answer(call: Call, argv: &[String], seconds: u64, checked: bool) -> Result<String, Error> {
    let done = call.run().map_err(|error| match error {
        ProcError::NotFound(program) => Error::at(&program, Errno::ENOENT),
        ProcError::NotStarted { program, error } => Error::at(&program, error),
        ProcError::Timeout(_) => Error::Timeout {
            argv: argv.to_vec(),
            seconds,
        },
        ProcError::Stopped => match signals::check() {
            Err(stopped) => Error::Other(stopped),
            Ok(()) => Error::unnamed(io::Error::from(io::ErrorKind::Interrupted)),
        },
    })?;
    if checked && done.status != 0 {
        return Err(Error::Command {
            argv: argv.to_vec(),
            status: done.status,
        });
    }
    Ok(done.stdout)
}

/// What a command prints; one that fails is an error.
pub(super) fn run<S: AsRef<str>>(words: &[S]) -> Result<String, Error> {
    output(&argv(words), TIMEOUT, true)
}

/// Whether the quotas `quotaon -p` was asked about are on; its status says nothing.
pub(super) fn quotas_on(kind: &str, mount: &str) -> Result<bool, Error> {
    let said = output(&argv(&["quotaon", kind, mount]), TIMEOUT, false)?;
    let whole = |text: Option<char>| text.is_none_or(|c| !(c.is_alphanumeric() || c == '_'));
    let mut found = said.match_indices("is on");
    Ok(found.any(|(at, words)| {
        let before = said.get(..at).and_then(|text| text.chars().next_back());
        let after = said.get(at + words.len()..);
        whole(before) && whole(after.and_then(|text| text.chars().next()))
    }))
}

pub(super) fn xfs_quota(mount: &str, command: &str) -> Result<String, Error> {
    run(&["xfs_quota", "-x", "-c", command, mount])
}

/// Makes a tree a project's. `xfs_quota` cuts its command at every space, quoted or not, so the
/// path goes to it as a line of a projects file of our own (projects(5)).
pub(super) fn xfs_project(mount: &str, path: &str, id: i64) -> Result<(), Error> {
    let command = format!("project -s {id}");
    let argv = argv(&["xfs_quota", "-x", "-D", "/dev/stdin", "-c", &command, mount]);
    let mut line = format!("{id}:").into_bytes();
    line.extend_from_slice(&names::bytes(path));
    line.push(b'\n');
    let call = Call::new(argv.iter().cloned(), Duration::from_secs(TIMEOUT)).input(line);
    answer(call, &argv, TIMEOUT, true).map(drop)
}

/// The size and the bytes used of the file system at a mount point.
pub(super) fn space(mount: &str) -> Result<(i64, i64), Error> {
    let st = statvfs(names::os(mount).as_os_str()).map_err(|error| Error::at(mount, error))?;
    let bytes = |blocks: u64| i64::try_from(blocks.saturating_mul(st.fragment_size()));
    let used = st.blocks().saturating_sub(st.blocks_free());
    Ok((
        bytes(st.blocks()).unwrap_or(i64::MAX),
        bytes(used).unwrap_or(i64::MAX),
    ))
}

/// What a step does.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Action {
    /// A step that only says something.
    Nothing,
    Run(Vec<String>),
    /// A command that reads a whole file system or tree.
    Scan(Vec<String>),
    RemoveFile(String),
    /// Makes a tree a project's, new files there inheriting it.
    SetProject {
        mount: String,
        path: String,
        id: i64,
    },
    /// A project's hard limit in KiB, 0 for none.
    LimitProject {
        mount: String,
        id: i64,
        hard: i64,
    },
    /// Fails, saying why nobody is held to the limits.
    NotReady(String),
}

/// A step, and the line that says it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Step {
    pub(super) text: String,
    pub(super) action: Action,
}

impl Step {
    /// A command, said as it is typed.
    pub(super) fn run(argv: Vec<String>) -> Self {
        Step {
            text: argv.join(" "),
            action: Action::Run(argv),
        }
    }

    /// Whether the steps after it stand on it: limits on quotas that are not counted or not on
    /// hold nobody, and the quota file of quotas still on must stay.
    pub(super) fn is_needed(&self) -> bool {
        ["quotacheck", "quotaon", "quotaoff"]
            .iter()
            .any(|command| self.runs(command))
    }

    /// Whether it runs a program.
    pub(super) fn runs(&self, program: &str) -> bool {
        match &self.action {
            Action::Run(argv) | Action::Scan(argv) => {
                argv.first().is_some_and(|first| first == program)
            }
            Action::Nothing
            | Action::RemoveFile(_)
            | Action::SetProject { .. }
            | Action::LimitProject { .. }
            | Action::NotReady(_) => false,
        }
    }

    /// The hard limits of a user, soft ones none.
    pub(super) fn set_quota(user: &str, blocks: i64, files: i64, mount: &str) -> Self {
        let (blocks, files) = (blocks.to_string(), files.to_string());
        Step::run(argv(&[
            "setquota", "-u", user, "0", &blocks, "0", &files, mount,
        ]))
    }
}

impl Action {
    pub(super) fn take(&self) -> Result<(), Error> {
        match self {
            Action::Nothing => Ok(()),
            Action::Run(argv) => run(argv).map(drop),
            Action::Scan(argv) => scan(argv),
            Action::RemoveFile(path) => {
                fs::remove_file(names::path(path)).map_err(|error| Error::at(path, error))
            }
            Action::SetProject { mount, path, id } => projects::set(mount, path, *id),
            Action::LimitProject { mount, id, hard } => projects::limit(mount, *id, *hard),
            Action::NotReady(why) => Err(Error::Refused(format!(
                "{why}: run playbooks/generic/disk-quota.yml"
            ))),
        }
    }
}

/// Runs a command that reads a whole file system or tree: low priority, a day.
pub(super) fn scan(argv: &[String]) -> Result<(), Error> {
    let words: Vec<String> = LOW.iter().map(|&word| word.to_owned()).collect();
    output(&[words.as_slice(), argv].concat(), SCAN_TIMEOUT, true).map(drop)
}
