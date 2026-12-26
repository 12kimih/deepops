//! The Slurm reads everyone on a host would make alike, made once for all of them, so people
//! watching `sq` together cost slurmctld what one does.
//!
//! `ct_slurm` sends the reads that are the same whoever asks to this program's unix socket when
//! the host has it. Each is answered from the last read of its kind while that read is under
//! `--max-age` seconds old, else Slurm is read again: one read of a kind at a time, however many
//! ask. A failed read is answered as failed for as long, so a slurmctld in trouble is not asked
//! again by every watcher. It leaves after `--idle` seconds without a request: systemd starts it
//! again at the next.
//!
//! Where Slurm shows each person their own (`PrivateData` naming nodes, partitions or jobs) the
//! reads differ by who asks: it answers "private" and each tool reads Slurm itself.
//!
//! A request is a kind and a newline; the reply is "ok" and a newline and Slurm's JSON,
//! "private", or "error " and why.

mod answers;

use std::env;
use std::io::{self, Read as _, Write as _};
use std::os::fd::{AsFd as _, AsRawFd as _};
use std::os::unix::net::{UnixListener, UnixStream};
use std::process::ExitCode;
use std::thread;
use std::time::{Duration, Instant};

use ct_cli::plain::{Arg, Given, Parser};
use ct_slurm::Slurm;
use ct_sys::exits::{CANNOT_RUN, Failure, OK, numbered};
use ct_sys::{output, signals};
use ct_text::number::parse_float;
use ct_text::text::strip;
use nix::errno::Errno;
use nix::poll::{PollFd, PollFlags, poll};
use nix::unistd::close;
use rustix::process::{PidfdFlags, PidfdGetfdFlags, getpid, pidfd_getfd, pidfd_open};

use crate::ended::unplanned;
use answers::Share;

const NAME: &str = "slurm-share";
const DESCRIPTION: &str = "slurm_share: the Slurm reads everyone on a host would make alike, made once for all of them, so people watching `sq` together cost slurmctld what one does.";
/// The first socket systemd passes (`sd_listen_fds(3)`).
const LISTEN_FD: i32 = 3;
/// How long a client may say nothing, or take over its reply. Every request begun is waited for
/// before the program leaves, so one stopped client (Ctrl-Z) would else keep everybody of the
/// host without an answer.
const CLIENT: Duration = Duration::from_secs(5);
/// How long a client waits that finds every descriptor in use.
const CROWDED: Duration = Duration::from_millis(100);
/// More of a request is not read: no kind is as long.
const REQUEST: usize = 64;

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let number = |text: &str| parse_float(text).is_some();
    let parser = Parser::new(
        NAME,
        DESCRIPTION,
        vec![
            Arg::option(&["--max-age"])
                .checked("float", number)
                .required()
                .help("seconds a read is reused"),
            Arg::option(&["--idle"])
                .checked("float", number)
                .default("60")
                .help("seconds without a request before it leaves"),
        ],
    );
    let given = match parser.parse(&arguments) {
        Ok(given) => given,
        Err(failure) => return ExitCode::from(failure.status().0),
    };
    let ours = env::var("LISTEN_PID").is_ok_and(|pid| pid == std::process::id().to_string());
    if !ours || env::var("LISTEN_FDS").as_deref() != Ok("1") {
        output::say("slurm-share: start it through its socket (systemd passes it one)");
        return ExitCode::from(CANNOT_RUN);
    }
    let seconds = |name| given_seconds(&given, name);
    let share = Share::new(Slurm::from_env(), seconds("max_age"));
    let served = passed_socket()
        .map_err(|error| Failure::File { path: None, error })
        .and_then(|listener| serve(&listener, &share, seconds("idle")));
    ExitCode::from(match served {
        Ok(()) => OK,
        Err(failure) => unplanned(NAME, &failure.to_string()).status().0,
    })
}

fn given_seconds(given: &Given, name: &str) -> f64 {
    // The parser took only what is a number.
    given.text(name).and_then(parse_float).unwrap_or(f64::NAN)
}

/// The listening socket this process was started with. A descriptor known by its number alone is
/// taken over through the kernel's own call for that, on this very process: it says whether the
/// number is one, where the standard library can only be promised so.
fn passed_socket() -> io::Result<UnixListener> {
    let own = pidfd_open(getpid(), PidfdFlags::empty())?;
    if own.as_raw_fd() == LISTEN_FD {
        // The number was free, and is this very descriptor's now.
        return Err(Errno::EBADF.into());
    }
    let listener = UnixListener::from(pidfd_getfd(own, LISTEN_FD, PidfdGetfdFlags::empty())?);
    // Asks what only a socket answers.
    listener.local_addr()?;
    // The one taken over is closed in each program started here; the one passed would not be, and
    // a scontrol that outlives this program would hold the socket.
    close(LISTEN_FD)?;
    Ok(listener)
}

/// Answers on the socket until so many seconds pass without a request; the requests being
/// answered then are finished first.
fn serve(listener: &UnixListener, share: &Share, idle: f64) -> Result<(), Failure> {
    thread::scope(|answering| {
        while waits(listener, idle)? {
            let client = match listener.accept() {
                Ok((client, _)) => client,
                // One that left before it was taken up is no request. Where the process has no
                // descriptor left the client stays in the queue and is seen again at once: a
                // moment for those being answered to give theirs back.
                Err(error) => {
                    if matches!(
                        error.raw_os_error().map(Errno::from_raw),
                        Some(Errno::EMFILE | Errno::ENFILE)
                    ) {
                        thread::sleep(CROWDED);
                    }
                    continue;
                }
            };
            let started =
                thread::Builder::new().spawn_scoped(answering, move || answer(&client, share));
            if let Err(error) = started {
                output::say(&format!(
                    "{NAME}: a client not answered: {}",
                    numbered(&error)
                ));
            }
        }
        // The scope waits for every client here, none longer than its time ([`CLIENT`]).
        Ok(())
    })
}

/// Whether a client comes within so many seconds.
fn waits(listener: &UnixListener, seconds: f64) -> Result<bool, Failure> {
    let idle = Duration::try_from_secs_f64(seconds.max(0.0)).unwrap_or(Duration::MAX);
    let until = Instant::now().checked_add(idle);
    loop {
        let left = until.map_or(Duration::MAX, |until| {
            until.saturating_duration_since(Instant::now())
        });
        let wait = if left.is_zero() {
            nix::poll::PollTimeout::ZERO
        } else {
            signals::milliseconds(left)
        };
        let mut waited = [PollFd::new(listener.as_fd(), PollFlags::POLLIN)];
        match poll(&mut waited, wait) {
            Ok(0) if left.is_zero() => return Ok(false),
            Ok(0) | Err(Errno::EINTR) => {}
            Ok(_) => return Ok(true),
            Err(error) => {
                return Err(Failure::File {
                    path: None,
                    error: error.into(),
                });
            }
        }
    }
}

/// Reads one client's request and answers it.
fn answer(client: &UnixStream, share: &Share) {
    // A client whose time is over, or that is gone, is let go: nobody is left to be told.
    drop(request(client).and_then(|kind| reply(client, &share.answer(&kind))));
}

/// Writes a reply within a client's time, however slowly it reads.
fn reply(mut client: &UnixStream, reply: &[u8]) -> io::Result<()> {
    let until = Instant::now() + CLIENT;
    let mut left = reply;
    while !left.is_empty() {
        let time = until.saturating_duration_since(Instant::now());
        if time.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        client.set_write_timeout(Some(time))?;
        match client.write(left) {
            Ok(count) => left = left.get(count..).unwrap_or_default(),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

/// The first line of what a client sends, or as much of it as counts. More is taken in with it
/// and let go: a socket closed on bytes nobody read takes the answer back from the client. A
/// client's time is for all of it: counted anew for each read, one that sent a byte every few
/// seconds held the program for minutes.
fn request(mut client: &UnixStream) -> io::Result<String> {
    let until = Instant::now() + CLIENT;
    let mut sent = Vec::new();
    let mut some = [0; 4096];
    while sent.len() < REQUEST && !sent.contains(&b'\n') {
        let time = until.saturating_duration_since(Instant::now());
        if time.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        client.set_read_timeout(Some(time))?;
        match client.read(&mut some) {
            Ok(0) => break,
            Ok(count) => sent.extend(some.iter().take(count)),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(error),
        }
    }
    let line = sent.split(|&b| b == b'\n').next().unwrap_or_default();
    let text: String = line
        .iter()
        .take(REQUEST)
        .map(|&b| {
            if b.is_ascii() {
                char::from(b)
            } else {
                char::REPLACEMENT_CHARACTER
            }
        })
        .collect();
    Ok(strip(&text).to_owned())
}
