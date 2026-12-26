//! The one way to start a program, and it is always bounded.
//!
//! A program that never answers (a Slurm request the client retries for ever, a read from a hung
//! mount) hangs whatever waits for it. Each runs in a process group of its own, and on a timeout
//! or Ctrl-C the whole group is killed: what a pipeline started would outlive its shell. Every
//! one answers in one locale, whatever the host's or the person's is, since its words are read.

use std::borrow::Cow;
use std::collections::VecDeque;
use std::ffi::OsStr;
use std::fmt;
use std::fs::File;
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

use ct_text::text::repr;

use crate::signals;

/// Between two looks whether a signal asked this process to end. A signal ends the wait of the
/// one thread it is given to, and which one that is the kernel says.
const LOOK: Duration = Duration::from_millis(500);
/// How long the pipes of a killed group are drained before they are given up.
const REAP: Duration = Duration::from_secs(5);
/// The locale of every program started: English, plain dates, UTF-8 names whole.
const LOCALE: &str = "C.UTF-8";

/// A program to run, with its arguments and its time.
#[derive(Debug)]
pub struct Call {
    argv: Vec<String>,
    timeout: Duration,
    input: Input,
    output: Output,
    environment: Vec<(String, String)>,
    directory: Option<PathBuf>,
    without: Vec<String>,
    paths: Vec<PathBuf>,
}

/// Where a program's standard input comes from.
#[derive(Debug)]
enum Input {
    /// This process's own.
    Inherited,
    Bytes(Vec<u8>),
    File(File),
}

/// Where what a program says goes.
#[derive(Debug)]
enum Output {
    /// To the caller, both kinds.
    Captured,
    /// Where this process's own goes: the terminal, the journal.
    Inherited,
    /// Standard output into a file, standard error where this process's own goes.
    File(File),
}

/// The same with its output as it came: a dump, an archive.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Raw {
    /// Its exit status; minus the signal that ended it.
    pub status: i32,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}

impl Raw {
    /// The same as text, as `subprocess` gives it.
    pub fn text(self) -> Done {
        Done {
            status: self.status,
            stdout: decoded(&self.stdout),
            stderr: decoded(&self.stderr),
        }
    }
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

/// A program that did not do its work ([`Call::check`]). Its text is the Python's of the same
/// failure, which names the whole command: a secret goes to a program by its input or its
/// environment, never as an argument.
#[derive(Debug)]
pub struct Failed {
    pub argv: Vec<String>,
    pub how: How,
}

/// How it failed.
#[derive(Debug)]
pub enum How {
    /// It ended with a status other than 0, or minus the signal that ended it.
    Ended(Raw),
    Timeout(Duration),
    NotStarted(io::Error),
    /// A signal this process caught ended the wait.
    Stopped,
}

impl std::error::Error for Failed {}

impl fmt::Display for Failed {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let words: Vec<String> = self.argv.iter().map(|word| repr(word)).collect();
        let command = format!("Command '[{}]'", words.join(", "));
        match &self.how {
            How::Ended(Raw { status, .. }) if *status >= 0 => {
                write!(f, "{command} returned non-zero exit status {status}.")
            }
            How::Ended(Raw { status, .. }) => {
                let number = status.unsigned_abs();
                match signal_name(number) {
                    Some(name) => write!(f, "{command} died with <Signals.{name}: {number}>."),
                    None => write!(f, "{command} died with unknown signal {number}."),
                }
            }
            How::Timeout(limit) => {
                write!(
                    f,
                    "{command} timed out after {} seconds",
                    limit.as_secs_f64()
                )
            }
            How::NotStarted(error) => {
                let program = self.argv.first().map(String::as_str).unwrap_or_default();
                write!(f, "{}: {}", crate::exits::numbered(error), repr(program))
            }
            How::Stopped => f.write_str("interrupted"),
        }
    }
}

/// The name Python's `signal.Signals` has for a number.
fn signal_name(number: u32) -> Option<&'static str> {
    match number {
        // SIGSTKFLT, which nothing sends: Python has a name for it from 3.11 on.
        16 => None,
        34 => Some("SIGRTMIN"),
        64 => Some("SIGRTMAX"),
        _ => Signal::try_from(i32::try_from(number).ok()?)
            .ok()
            .map(Signal::as_str),
    }
}

impl Call {
    pub fn new<S: Into<String>>(argv: impl IntoIterator<Item = S>, timeout: Duration) -> Self {
        Call {
            argv: argv.into_iter().map(Into::into).collect(),
            timeout,
            input: Input::Inherited,
            output: Output::Captured,
            environment: Vec::new(),
            directory: None,
            without: Vec::new(),
            paths: Vec::new(),
        }
    }

    /// Bytes for the program's standard input.
    #[must_use]
    pub fn input(mut self, bytes: impl Into<Vec<u8>>) -> Self {
        self.input = Input::Bytes(bytes.into());
        self
    }

    /// A file as the program's standard input.
    #[must_use]
    pub fn input_file(mut self, file: File) -> Self {
        self.input = Input::File(file);
        self
    }

    /// What it says goes where this process's own words go, and the result holds none of it.
    #[must_use]
    pub fn inherit(mut self) -> Self {
        self.output = Output::Inherited;
        self
    }

    /// Its standard output goes into a file, its standard error where this process's own goes.
    #[must_use]
    pub fn output_file(mut self, file: File) -> Self {
        self.output = Output::File(file);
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

    /// Without a variable this process has.
    #[must_use]
    pub fn without_env(mut self, name: &str) -> Self {
        self.without.push(name.to_owned());
        self
    }

    /// Paths of any bytes after the other arguments.
    #[must_use]
    pub fn paths(mut self, paths: impl IntoIterator<Item = PathBuf>) -> Self {
        self.paths.extend(paths);
        self
    }

    /// Runs it to its end, whatever its status is.
    pub fn run(self) -> Result<Done, Error> {
        self.run_raw().map(Raw::text)
    }

    /// Runs it to its end; any status but 0 is a failure, as every other end is.
    pub fn check(self) -> Result<Raw, Failed> {
        let mut argv = self.argv.clone();
        let paths = self.paths.iter().map(|path| path.to_string_lossy());
        argv.extend(paths.map(Cow::into_owned));
        let how = match self.run_raw() {
            Ok(raw) if raw.status == 0 => return Ok(raw),
            Ok(raw) => How::Ended(raw),
            Err(Error::Timeout(limit)) => How::Timeout(limit),
            Err(Error::NotFound(_)) => How::NotStarted(Errno::ENOENT.into()),
            Err(Error::NotStarted { error, .. }) => How::NotStarted(error),
            Err(Error::Stopped) => How::Stopped,
        };
        Err(Failed { argv, how })
    }

    /// [`Call::run`], its output as the bytes it wrote.
    pub fn run_raw(mut self) -> Result<Raw, Error> {
        let program = self.argv.first().cloned().unwrap_or_default();
        let deadline = Instant::now() + self.timeout;
        let mut child = self.start().map_err(|error| not_started(&program, error))?;
        let mut group = Group {
            leader: leader(&child),
            ended: false,
        };
        let input = match &self.input {
            Input::Bytes(bytes) => bytes.as_slice(),
            Input::Inherited | Input::File(_) => &[],
        };
        match communicate(&mut child, input, deadline) {
            Ok((status, stdout, stderr)) => {
                group.ended = true;
                Ok(Raw {
                    status: number(status),
                    stdout,
                    stderr,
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

    fn start(&mut self) -> io::Result<Child> {
        self.command()?.spawn()
    }

    /// The command as it is spawned; it takes the files with it.
    fn command(&mut self) -> io::Result<Command> {
        let (program, arguments) = self.argv.split_first().ok_or(io::ErrorKind::InvalidInput)?;
        #[expect(
            clippy::disallowed_methods,
            reason = "the one place that starts programs"
        )]
        let mut command = Command::new(program);
        command
            .args(arguments)
            .args(&self.paths)
            .env_remove("LANGUAGE")
            .envs(self.environment.iter().map(|(name, value)| (name, value)))
            .env("LC_ALL", LOCALE)
            .process_group(0);
        if let Some(directory) = &self.directory {
            command.current_dir(directory);
        }
        for name in &self.without {
            command.env_remove(name);
        }
        match std::mem::replace(&mut self.output, Output::Inherited) {
            Output::Captured => command.stdout(Stdio::piped()).stderr(Stdio::piped()),
            Output::Inherited => command.stdout(Stdio::inherit()).stderr(Stdio::inherit()),
            Output::File(file) => command.stdout(file).stderr(Stdio::inherit()),
        };
        match &self.input {
            Input::Inherited => {}
            Input::Bytes(_) => {
                command.stdin(Stdio::piped());
            }
            Input::File(file) => {
                command.stdin(file.try_clone()?);
            }
        }
        Ok(command)
    }
}

/// Why a program did not start.
fn not_started(program: &str, error: io::Error) -> Error {
    let program = program.to_owned();
    if error.kind() == io::ErrorKind::NotFound {
        Error::NotFound(program)
    } else {
        Error::NotStarted { program, error }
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
    let mut buffer = vec![0; PIPE];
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
        if at_stdout && take(stdout.as_mut(), &mut buffer, &mut out)? {
            stdout = None;
        }
        if at_stderr && take(stderr.as_mut(), &mut buffer, &mut err)? {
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

/// As much as a pipe holds, by default.
const PIPE: usize = 1 << 16;

/// Reads what is there, by way of the buffer; whether the pipe has ended.
fn take(pipe: Option<&mut impl Read>, buffer: &mut [u8], into: &mut Vec<u8>) -> io::Result<bool> {
    let Some(pipe) = pipe else { return Ok(true) };
    match pipe.read(buffer) {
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

/// The time left up to the next look, in a poll's own unit, unless it is over or Ctrl-C was
/// pressed.
fn remaining(deadline: Instant) -> Result<PollTimeout, Cut> {
    if signals::check().is_err() {
        return Err(Cut::Stopped);
    }
    let left = deadline.saturating_duration_since(Instant::now());
    if left.is_zero() {
        return Err(Cut::Timeout);
    }
    Ok(signals::milliseconds(left.min(LOOK)))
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
        let program = argv.first().copied().unwrap_or_default();
        let mut child = Call::new(argv.iter().copied(), silence)
            .command()
            .and_then(|mut command| command.stderr(Stdio::inherit()).spawn())
            .map_err(|error| not_started(program, error))?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| not_started(program, io::ErrorKind::BrokenPipe.into()))?;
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
        let mut until = Instant::now() + self.silence;
        loop {
            if let Some(line) = self.ready.pop_front() {
                return Ok(Some(line));
            }
            let mut waited = [PollFd::new(self.stdout.as_fd(), PollFlags::POLLIN)];
            let wait = match remaining(until) {
                Ok(wait) => wait,
                Err(Cut::Timeout) => return Err(Error::Timeout(self.silence)),
                Err(_) => return Err(Error::Stopped),
            };
            match poll(&mut waited, wait) {
                Ok(0) | Err(Errno::EINTR) => continue,
                Ok(_) => {}
                Err(error) => return Err(not_started("poll", error.into())),
            }
            let mut buffer = vec![0; PIPE];
            let ended = take(Some(&mut self.stdout), &mut buffer, &mut self.pending)
                .map_err(|error| not_started("read", error))?;
            until = Instant::now() + self.silence;
            self.part();
            if ended && self.ready.is_empty() {
                return Ok(None);
            }
        }
    }

    /// Takes the whole lines out of what is pending.
    fn part(&mut self) {
        let Some(end) = self.pending.iter().rposition(|&b| b == b'\n') else {
            return;
        };
        let rest = self.pending.split_off(end + 1);
        self.pending.truncate(end);
        let lines = self.pending.split(|&b| b == b'\n');
        self.ready
            .extend(lines.map(|line| String::from_utf8_lossy(line).into_owned()));
        self.pending = rest;
    }

    /// The program's exit status, once it closed its output and is about to end; one that does
    /// not is killed.
    pub fn status(&mut self) -> io::Result<i32> {
        let until = Instant::now() + REAP;
        while Instant::now() < until {
            if let Some(status) = self.child.try_wait()? {
                return Ok(number(status));
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        if let Some(leader) = leader(&self.child) {
            _ = killpg(leader, Signal::SIGKILL);
        }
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
pub fn become_program(argv: &[String], environment: &[(&str, &OsStr)]) -> io::Error {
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
    fn files_and_inherited_outputs_are_bounded_and_ended_alike() {
        let place = std::env::temp_dir().join(format!("ct-sys-proc-{}", std::process::id()));
        std::fs::create_dir_all(&place).unwrap();
        let (from, into) = (place.join("from"), place.join("into"));
        File::create(&from)
            .unwrap()
            .write_all(b"a\xff\r\n")
            .unwrap();
        let copy = Call::new(["cat"], Duration::from_secs(20))
            .input_file(File::open(&from).unwrap())
            .output_file(File::create(&into).unwrap());
        assert_eq!(copy.check().unwrap().stdout, b"");
        assert_eq!(std::fs::read(&into).unwrap(), b"a\xff\r\n");
        // What it started writes on for as long as it lives: it must not outlive the timeout.
        let began = Instant::now();
        let late =
            shell("(sleep 1; echo late) & sleep 30", 200).output_file(File::create(&into).unwrap());
        assert!(matches!(late.check().unwrap_err().how, How::Timeout(_)));
        std::thread::sleep(Duration::from_millis(1500));
        assert_eq!(std::fs::read(&into).unwrap(), b"");
        assert!(matches!(
            shell("sleep 30", 200).inherit().run(),
            Err(Error::Timeout(_))
        ));
        assert!(began.elapsed() < Duration::from_secs(10));
        std::fs::remove_dir_all(&place).unwrap();
    }

    #[test]
    fn a_stream_that_falls_silent_is_told_of_whatever_the_wait_is_cut_into() {
        let silence = LOOK * 2;
        let mut stream = Stream::start(&["sh", "-c", "echo a; echo b; sleep 30"], silence).unwrap();
        let began = Instant::now();
        assert_eq!(stream.next_line().unwrap().as_deref(), Some("a"));
        assert_eq!(stream.next_line().unwrap().as_deref(), Some("b"));
        assert!(matches!(stream.next_line(), Err(Error::Timeout(_))));
        assert!(began.elapsed() < silence * 5, "{:?}", began.elapsed());
    }

    #[test]
    fn a_stream_gives_whole_lines_however_they_come() {
        let script = "printf 'a\n\nb'; sleep 0.1; printf 'c\nend'";
        let mut stream = Stream::start(&["sh", "-c", script], Duration::from_secs(20)).unwrap();
        let mut lines = Vec::new();
        while let Some(line) = stream.next_line().unwrap() {
            lines.push(line);
        }
        assert_eq!(lines, ["a", "", "bc"]);
        assert_eq!(stream.status().unwrap(), 0);
    }

    #[test]
    fn a_variable_taken_out_is_not_the_programs() {
        // HOME is one every test has.
        let left = shell("printf %s \"${HOME-none}\"", 20_000)
            .without_env("HOME")
            .run()
            .unwrap();
        assert_eq!(left.stdout, "none");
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
