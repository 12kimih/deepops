//! A program read line by line while it runs.

use std::collections::VecDeque;
use std::fmt;
use std::io;
use std::os::fd::AsFd as _;
use std::process::{Child, ChildStdout, Stdio};
use std::time::{Duration, Instant};

use nix::errno::Errno;
use nix::poll::{PollFd, PollFlags, poll};
use nix::sys::signal::{Signal, killpg};
use nix::sys::wait::{Id as WaitId, WaitPidFlag, WaitStatus, waitid};
use nix::unistd::Pid;

use crate::time::deadline;

use super::{Call, Cut, Error, PIPE, REAP, leader, not_started, remaining, take};

/// Lines a program prints as it runs until it is stopped (a probe). Its bound is silence, not an
/// end. When this is dropped the program gets SIGTERM, so it can end cleanly (bpftrace
/// detaches its probes), then its whole group SIGKILL.
#[derive(Debug)]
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
        let mut until = deadline(self.silence);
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
            until = deadline(self.silence);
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

    /// How the program ended whose lines did: its exit status, or that it closed its output and
    /// runs on, waited for [`REAP`] at most.
    pub fn ending(&mut self) -> io::Result<Ending> {
        // Left to be waited for: its pid names its group until this is dropped.
        let how = leader(&self.child).and_then(exit_awaited);
        Ok(match how {
            Some(WaitStatus::Exited(_, status)) => Ending::Exited(status),
            Some(WaitStatus::Signaled(_, signal, _)) => Ending::Exited(-(signal as i32)),
            _ => Ending::RunsOn,
        })
    }

    pub fn id(&self) -> u32 {
        self.child.id()
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        // Nothing waits for the program before this: its pid names its group and nobody else's,
        // also once it has ended, and what it left running goes with it.
        if let Some(leader) = leader(&self.child) {
            _ = killpg(leader, Signal::SIGTERM);
            _ = exit_awaited(leader);
            _ = killpg(leader, Signal::SIGKILL);
            // One stuck in the kernel, where no signal ends it, is not waited for: it is init's
            // once this process ends.
            _ = exit_awaited(leader);
            drop(self.child.try_wait());
        }
    }
}

/// How a program ended whose lines did.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ending {
    /// Its exit status; minus the signal that ended it.
    Exited(i32),
    /// It closed its output and did not exit.
    RunsOn,
}

impl fmt::Display for Ending {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Ending::Exited(status) => write!(f, "exited {status}"),
            Ending::RunsOn => {
                let bound = REAP.as_secs();
                write!(
                    f,
                    "closed its output and did not exit in {bound} s: stopped"
                )
            }
        }
    }
}

/// How a child ended, waited for [`REAP`] at most, None where it has not; it is left to be waited
/// for, so its pid is still its own.
fn exit_awaited(child: Pid) -> Option<WaitStatus> {
    let flags = WaitPidFlag::WEXITED | WaitPidFlag::WNOHANG | WaitPidFlag::WNOWAIT;
    let until = deadline(REAP);
    loop {
        match waitid(WaitId::Pid(child), flags) {
            Ok(WaitStatus::StillAlive) => {}
            ended => return ended.ok(),
        }
        if Instant::now() >= until {
            return None;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[cfg(test)]
mod tests {
    use super::super::LOOK;
    use super::*;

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
        assert_eq!(stream.ending().unwrap(), Ending::Exited(0));
    }

    #[test]
    fn the_wait_for_an_end_has_one() {
        let within = Duration::from_secs(20);
        let mut killed = Stream::start(&["sh", "-c", "kill -9 $$"], within).unwrap();
        assert_eq!(killed.next_line().unwrap(), None);
        assert_eq!(killed.ending().unwrap(), Ending::Exited(-9));
        let mut stream = Stream::start(&["sh", "-c", "exec >&-; sleep 60"], within).unwrap();
        assert_eq!(stream.next_line().unwrap(), None);
        let began = Instant::now();
        assert_eq!(stream.ending().unwrap(), Ending::RunsOn);
        drop(stream);
        assert!(began.elapsed() < REAP * 3, "{:?}", began.elapsed());
    }
}
