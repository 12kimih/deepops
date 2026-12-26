//! The one way to start a program, and it is always bounded.
//!
//! A program that never answers (a Slurm request the client retries for ever, a read from a hung
//! mount) hangs whatever waits for it. Each runs in a process group of its own, and on a timeout
//! or Ctrl-C the whole group is killed: what a pipeline started would outlive its shell. Every
//! one answers in one locale, whatever the host's or the person's is, since its words are read.

use std::collections::VecDeque;
use std::io::{self, Read, Write as _};
use std::os::fd::AsFd;
use std::os::unix::process::{CommandExt as _, ExitStatusExt as _};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdout, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

use nix::errno::Errno;
use nix::fcntl::{FcntlArg, OFlag, fcntl};
use nix::poll::{PollFd, PollFlags, PollTimeout, poll};
use nix::sys::signal::{Signal, killpg};
use nix::sys::wait::{Id as WaitId, WaitPidFlag, WaitStatus, waitid};
use nix::unistd::Pid;

use crate::signals;

/// How long the pipes of a killed group are drained before they are given up.
const REAP: Duration = Duration::from_secs(5);
/// The locale of every program started: English, plain dates, UTF-8 names whole.
const LOCALE: &str = "C.UTF-8";

/// A program to run, with its arguments and its time.
#[derive(Debug, Clone)]
pub struct Call {
    argv: Vec<String>,
    timeout: Duration,
    input: Option<Vec<u8>>,
    environment: Vec<(String, String)>,
    directory: Option<PathBuf>,
}

/// What a program that ended left.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Done {
    /// Its exit status; minus the signal that ended it.
    pub status: i32,
    pub stdout: String,
    pub stderr: String,
}

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("command not found: {0}")]
    NotFound(String),
    #[error("{program}: {}", crate::exits::reason(error))]
    NotStarted { program: String, error: io::Error },
    #[error("timeout after {}s", .0.as_secs_f64())]
    Timeout(Duration),
    /// A signal this process caught ended the wait ([`signals::check`] tells which).
    #[error("interrupted")]
    Stopped,
}

impl Call {
    pub fn new<S: Into<String>>(argv: impl IntoIterator<Item = S>, timeout: Duration) -> Self {
        Call {
            argv: argv.into_iter().map(Into::into).collect(),
            timeout,
            input: None,
            environment: Vec::new(),
            directory: None,
        }
    }

    /// Bytes for the program's standard input.
    #[must_use]
    pub fn input(mut self, bytes: impl Into<Vec<u8>>) -> Self {
        self.input = Some(bytes.into());
        self
    }

    /// A variable beside those of this process.
    #[must_use]
    pub fn env(mut self, name: &str, value: &str) -> Self {
        self.environment.push((name.to_owned(), value.to_owned()));
        self
    }

    /// Where it runs, for a program that writes where it stands.
    #[must_use]
    pub fn directory(mut self, path: &Path) -> Self {
        self.directory = Some(path.to_owned());
        self
    }

    /// Runs it to its end, whatever its status is.
    pub fn run(self) -> Result<Done, Error> {
        let program = self.argv.first().cloned().unwrap_or_default();
        let deadline = Instant::now() + self.timeout;
        let mut child = self.start().map_err(|error| match error.kind() {
            io::ErrorKind::NotFound => Error::NotFound(program.clone()),
            _ => Error::NotStarted {
                program: program.clone(),
                error,
            },
        })?;
        let mut group = Group {
            leader: leader(&child),
            ended: false,
        };
        match communicate(
            &mut child,
            self.input.as_deref().unwrap_or_default(),
            deadline,
        ) {
            Ok((status, stdout, stderr)) => {
                group.ended = true;
                Ok(Done {
                    status: number(status),
                    stdout: decoded(&stdout),
                    stderr: decoded(&stderr),
                })
            }
            Err(why) => {
                drop(group);
                // Its words no longer count, and a process that left the group may hold the pipes.
                drop(communicate(&mut child, &[], Instant::now() + REAP));
                Err(match why {
                    Cut::Timeout => Error::Timeout(self.timeout),
                    Cut::Stopped => Error::Stopped,
                    Cut::Broken(error) => Error::NotStarted { program, error },
                })
            }
        }
    }

    fn start(&self) -> io::Result<Child> {
        self.command()?.spawn()
    }

    fn command(&self) -> io::Result<Command> {
        let (program, arguments) = self.argv.split_first().ok_or(io::ErrorKind::InvalidInput)?;
        #[expect(
            clippy::disallowed_methods,
            reason = "the one place that starts programs"
        )]
        let mut command = Command::new(program);
        command
            .args(arguments)
            .env_remove("LANGUAGE")
            .envs(self.environment.iter().map(|(name, value)| (name, value)))
            .env("LC_ALL", LOCALE)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .process_group(0);
        if let Some(directory) = &self.directory {
            command.current_dir(directory);
        }
        if self.input.is_some() {
            command.stdin(Stdio::piped());
        }
        Ok(command)
    }
}

/// `outcome` of the Python: a status and stripped text, never an error: 124 for a timeout, 127
/// for a missing program and 126 for one that cannot be started, as a shell has them.
pub fn outcome(call: Call) -> Done {
    let failed = |status, stderr| Done {
        status,
        stdout: String::new(),
        stderr,
    };
    match call.run() {
        Ok(done) => Done {
            status: done.status,
            stdout: ct_text::text::strip(&done.stdout).to_owned(),
            stderr: ct_text::text::strip(&done.stderr).to_owned(),
        },
        Err(error @ (Error::Timeout(_) | Error::Stopped)) => failed(124, error.to_string()),
        Err(error @ Error::NotFound(_)) => failed(127, error.to_string()),
        Err(error @ Error::NotStarted { .. }) => failed(126, error.to_string()),
    }
}

/// An exit status as Python has it: minus the signal that ended the program.
fn number(status: ExitStatus) -> i32 {
    status
        .code()
        .unwrap_or_else(|| -status.signal().unwrap_or(0))
}

/// The child's process group, killed when this goes unless it ended by itself.
struct Group {
    leader: Option<Pid>,
    ended: bool,
}

impl Drop for Group {
    fn drop(&mut self) {
        if let Some(leader) = self.leader.filter(|_| !self.ended) {
            // The group may be gone already, which is all that was wanted.
            _ = killpg(leader, Signal::SIGKILL);
        }
    }
}

fn leader(child: &Child) -> Option<Pid> {
    i32::try_from(child.id()).ok().map(Pid::from_raw)
}

/// Why a program was not waited for to its end.
enum Cut {
    Timeout,
    Stopped,
    Broken(io::Error),
}

impl From<io::Error> for Cut {
    fn from(error: io::Error) -> Self {
        Cut::Broken(error)
    }
}

impl From<Errno> for Cut {
    fn from(error: Errno) -> Self {
        Cut::Broken(error.into())
    }
}

/// Writes the input and reads both outputs at once, then waits for the end.
fn communicate(
    child: &mut Child,
    input: &[u8],
    deadline: Instant,
) -> Result<(ExitStatus, Vec<u8>, Vec<u8>), Cut> {
    let mut stdin = child.stdin.take();
    let mut stdout = child.stdout.take();
    let mut stderr = child.stderr.take();
    if let Some(pipe) = &stdin {
        never_block(pipe)?;
    }
    let (mut left, mut out, mut err) = (input, Vec::new(), Vec::new());
    while stdin.is_some() || stdout.is_some() || stderr.is_some() {
        if left.is_empty() {
            stdin = None;
        }
        let wait = remaining(deadline)?;
        let mut waited = Vec::with_capacity(3);
        waited.extend(
            stdin
                .as_ref()
                .map(|pipe| PollFd::new(pipe.as_fd(), PollFlags::POLLOUT)),
        );
        waited.extend(
            stdout
                .as_ref()
                .map(|pipe| PollFd::new(pipe.as_fd(), PollFlags::POLLIN)),
        );
        waited.extend(
            stderr
                .as_ref()
                .map(|pipe| PollFd::new(pipe.as_fd(), PollFlags::POLLIN)),
        );
        if waited.is_empty() {
            break;
        }
        match poll(&mut waited, wait) {
            Ok(_) => {}
            Err(Errno::EINTR) => continue,
            Err(error) => return Err(error.into()),
        }
        let mut ready = waited
            .iter()
            .map(|fd| fd.any().unwrap_or(false))
            .collect::<Vec<_>>()
            .into_iter();
        let at_stdin = stdin.is_some() && ready.next().unwrap_or(false);
        let at_stdout = stdout.is_some() && ready.next().unwrap_or(false);
        let at_stderr = stderr.is_some() && ready.next().unwrap_or(false);
        if at_stdin && let Some(pipe) = &mut stdin {
            match pipe.write(left) {
                Ok(count) => left = left.get(count..).unwrap_or_default(),
                // The program reads no more of it, which is its right.
                Err(error) if error.kind() == io::ErrorKind::BrokenPipe => left = &[],
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {}
                Err(error) => return Err(error.into()),
            }
        }
        if at_stdout && take(stdout.as_mut(), &mut out)? {
            stdout = None;
        }
        if at_stderr && take(stderr.as_mut(), &mut err)? {
            stderr = None;
        }
    }
    let mut pause = Duration::from_micros(50);
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok((status, out, err));
        }
        remaining(deadline)?;
        std::thread::sleep(pause);
        pause = (pause * 2).min(Duration::from_millis(20));
    }
}

/// Reads what is there; whether the pipe has ended.
fn take(pipe: Option<&mut impl Read>, into: &mut Vec<u8>) -> io::Result<bool> {
    let Some(pipe) = pipe else { return Ok(true) };
    let mut buffer = vec![0; 1 << 16];
    match pipe.read(&mut buffer) {
        Ok(count) => {
            into.extend_from_slice(buffer.get(..count).unwrap_or_default());
            Ok(count == 0)
        }
        Err(error) if error.kind() == io::ErrorKind::Interrupted => Ok(false),
        Err(error) => Err(error),
    }
}

fn never_block(pipe: &impl AsFd) -> Result<(), Errno> {
    let flags = OFlag::from_bits_truncate(fcntl(pipe, FcntlArg::F_GETFL)?);
    fcntl(pipe, FcntlArg::F_SETFL(flags | OFlag::O_NONBLOCK)).map(|_| ())
}

/// The time left, in a poll's own unit, unless it is over or Ctrl-C was pressed.
fn remaining(deadline: Instant) -> Result<PollTimeout, Cut> {
    if signals::check().is_err() {
        return Err(Cut::Stopped);
    }
    let left = deadline.saturating_duration_since(Instant::now());
    if left.is_zero() {
        return Err(Cut::Timeout);
    }
    Ok(signals::milliseconds(left))
}

/// Text as `subprocess` gives it: bytes that are no UTF-8 replaced, every line end a newline.
fn decoded(bytes: &[u8]) -> String {
    let text = String::from_utf8_lossy(bytes);
    if text.contains('\r') {
        text.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        text.into_owned()
    }
}

/// Lines a program prints as it runs until it is stopped (a probe). Its bound is silence, not an
/// end. When this is dropped the program gets SIGTERM, so it can end cleanly (bpftrace
/// detaches its probes), then its whole group SIGKILL.
pub struct Stream {
    child: Child,
    stdout: ChildStdout,
    silence: Duration,
    pending: Vec<u8>,
    ready: VecDeque<String>,
}

impl Stream {
    pub fn start(argv: &[&str], silence: Duration) -> Result<Self, Error> {
        let program = argv.first().copied().unwrap_or_default().to_owned();
        let not_started = |error: io::Error| match error.kind() {
            io::ErrorKind::NotFound => Error::NotFound(program.clone()),
            _ => Error::NotStarted {
                program: program.clone(),
                error,
            },
        };
        let mut child = Call::new(argv.iter().copied(), silence)
            .command()
            .and_then(|mut command| command.stderr(Stdio::inherit()).spawn())
            .map_err(not_started)?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| not_started(io::ErrorKind::BrokenPipe.into()))?;
        Ok(Stream {
            child,
            stdout,
            silence,
            pending: Vec::new(),
            ready: VecDeque::new(),
        })
    }

    /// The next line, None once the program closed its output; an error after too long a
    /// silence. An end without a newline is no line.
    pub fn next_line(&mut self) -> Result<Option<String>, Error> {
        loop {
            if let Some(line) = self.ready.pop_front() {
                return Ok(Some(line));
            }
            let until = Instant::now() + self.silence;
            let mut waited = [PollFd::new(self.stdout.as_fd(), PollFlags::POLLIN)];
            let wait = match remaining(until) {
                Ok(wait) => wait,
                Err(Cut::Timeout) => return Err(Error::Timeout(self.silence)),
                Err(_) => return Err(Error::Stopped),
            };
            match poll(&mut waited, wait) {
                Ok(0) if Instant::now() >= until => return Err(Error::Timeout(self.silence)),
                Ok(0) | Err(Errno::EINTR) => continue,
                Ok(_) => {}
                Err(error) => {
                    return Err(Error::NotStarted {
                        program: "poll".to_owned(),
                        error: error.into(),
                    });
                }
            }
            let ended = take(Some(&mut self.stdout), &mut self.pending).map_err(|error| {
                Error::NotStarted {
                    program: "read".to_owned(),
                    error,
                }
            })?;
            while let Some(end) = self.pending.iter().position(|&b| b == b'\n') {
                let rest = self.pending.split_off(end + 1);
                let line = std::mem::replace(&mut self.pending, rest);
                self.ready.push_back(
                    String::from_utf8_lossy(line.strip_suffix(b"\n").unwrap_or(&line)).into_owned(),
                );
            }
            if ended && self.ready.is_empty() {
                return Ok(None);
            }
        }
    }

    /// The program's exit status, once it closed its output and is about to end.
    pub fn status(&mut self) -> io::Result<i32> {
        self.child.wait().map(number)
    }

    pub fn id(&self) -> u32 {
        self.child.id()
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        // While the program is not waited for, its pid names its group and nobody else's.
        if matches!(self.child.try_wait(), Ok(None))
            && let Some(leader) = leader(&self.child)
        {
            _ = killpg(leader, Signal::SIGTERM);
            let until = Instant::now() + REAP;
            while Instant::now() < until && still_runs(leader) {
                std::thread::sleep(Duration::from_millis(20));
            }
            _ = killpg(leader, Signal::SIGKILL);
        }
        // It has ended, or was killed: the wait is short.
        drop(self.child.wait());
    }
}

/// Whether a child has not ended yet, leaving it to be waited for.
fn still_runs(child: Pid) -> bool {
    let flags = WaitPidFlag::WEXITED | WaitPidFlag::WNOHANG | WaitPidFlag::WNOWAIT;
    matches!(
        waitid(WaitId::Pid(child), flags),
        Ok(WaitStatus::StillAlive)
    )
}

/// Becomes the program, in exactly this environment; returns only where it cannot.
pub fn become_program(argv: &[String], environment: &[(&str, &str)]) -> io::Error {
    let Some((program, arguments)) = argv.split_first() else {
        return io::ErrorKind::InvalidInput.into();
    };
    #[expect(
        clippy::disallowed_methods,
        reason = "a front command that only picks what runs starts nothing and waits for nothing"
    )]
    let mut command = Command::new(program);
    command
        .args(arguments)
        .env_clear()
        .envs(environment.iter().copied())
        .exec()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shell(script: &str, millis: u64) -> Call {
        Call::new(["sh", "-c", script], Duration::from_millis(millis))
    }

    #[test]
    fn both_outputs_larger_than_a_pipe_are_read() {
        let done = shell(
            "head -c 300000 /dev/zero | tr '\\0' a; head -c 300000 /dev/zero | tr '\\0' b >&2; exit 3",
            20_000,
        );
        let done = done.run().unwrap();
        assert_eq!(
            (done.status, done.stdout.len(), done.stderr.len()),
            (3, 300_000, 300_000)
        );
    }

    #[test]
    fn a_timeout_kills_what_the_program_started() {
        let began = Instant::now();
        let cut = shell("sleep 30 | cat", 200).run().unwrap_err();
        assert!(matches!(cut, Error::Timeout(_)), "{cut:?}");
        assert!(
            began.elapsed() < Duration::from_secs(4),
            "the pipe was held by a process that lived on"
        );
    }

    #[test]
    fn input_reaches_the_program_and_one_that_ignores_it_is_no_error() {
        let text = "x".repeat(200_000);
        assert_eq!(
            Call::new(["cat"], Duration::from_secs(20))
                .input(text.clone())
                .run()
                .unwrap()
                .stdout,
            text
        );
        assert_eq!(
            Call::new(["true"], Duration::from_secs(20))
                .input(text)
                .run()
                .unwrap()
                .status,
            0
        );
    }
}
