//! HTTP over a unix socket: the local API of a daemon that listens on one (dockerd's Engine
//! API, tailscaled's `LocalAPI`).
//!
//! The socket may be a person's (their own tailscaled's), so nothing behind it may hold a run
//! or fill its memory: there is one time for the whole call, and a bound on the answer. Even the
//! way to the socket may: on a filesystem that never answers the opening waits in the kernel past
//! every timeout and every signal. Where a person chose the place a child asks ([`ask`]), which
//! can be left behind.

use std::fs::OpenOptions;
use std::io::{self, Read as _, Write as _};
use std::os::fd::AsRawFd as _;
use std::os::unix::fs::OpenOptionsExt as _;
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::process::ExitCode;
use std::time::{Duration, Instant};

use ct_sys::exits::{CANNOT_RUN, UNKNOWN};
use ct_sys::output;
use ct_sys::proc::{self, Call};
use ct_text::number::{general, parse_float, parse_int};
use ct_text::text::{repr, strip, words};
use nix::fcntl::OFlag;
use nix::sys::socket::{AddressFamily, SockFlag, SockType, UnixAddr, connect, socket};

/// The longest line of an answer's head, and how many header lines it may have.
const LINE: usize = 65536;
const HEADERS: usize = 100;
/// The largest answer taken, in bytes: the list of a daemon's every container is some MiB.
const MOST: usize = 64 << 20;
/// How much used of an answer is kept before it is let go.
const USED: usize = 1 << 20;

/// Before the last word of a child of [`ask`]: what it was asked for. Who finds a child still in
/// the kernel in /proc knows it by this, a later run too, with no record kept of it.
pub(crate) const FOR: &str = "--for";
/// This program in the one binary.
pub(crate) const NAME: &str = "unix_http";
/// Why there is no answer.
#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("{}", ct_sys::exits::numbered(.0))]
    Socket(#[from] io::Error),
    /// Something came that is no HTTP, no whole answer or too much of one.
    #[error("{path}: {what}")]
    Answer { path: String, what: String },
}

/// What a daemon answered.
#[derive(Debug)]
pub(crate) struct Reply {
    pub(crate) status: i64,
    pub(crate) body: Vec<u8>,
}

/// A request without a body.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Request<'a> {
    pub(crate) method: &'a str,
    pub(crate) url: &'a str,
    pub(crate) host: &'a str,
    pub(crate) timeout: Duration,
}

/// The daemon's answer at a socket.
pub(crate) fn call(path: &Path, request: Request<'_>) -> Result<Reply, Error> {
    let mut wire = Wire {
        until: Instant::now() + request.timeout,
        stream: open(path)?,
        read: Vec::new(),
        used: 0,
    };
    let length = if request.method == "POST" {
        "Content-Length: 0\r\n"
    } else {
        ""
    };
    let head = format!(
        "{} {} HTTP/1.1\r\nHost: {}\r\nAccept-Encoding: identity\r\n{length}\r\n",
        request.method, request.url, request.host
    );
    let answer = |what: String| Error::Answer {
        path: path.display().to_string(),
        what,
    };
    wire.send(head.as_bytes())
        .map_err(Broken::from)
        .and_then(|()| wire.reply())
        .map_err(|broken| match broken {
            Broken::Socket(error) if is_late(&error) => answer(late(request.timeout)),
            Broken::Socket(error) => Error::Socket(error),
            Broken::Answer(what) => answer(what),
        })
}

/// [`call`] by a child process: no answer where there is no whole one in the request's time from
/// the child's start, the opening of the path in it. A child that waits in the kernel is killed
/// and left ([`Call`]): it ends once the filesystem answers or goes.
pub(crate) fn ask(path: &Path, request: Request<'_>, whose: &str) -> Result<Reply, Error> {
    let own = path.display().to_string();
    let seconds = general(request.timeout.as_secs_f64(), 6);
    let words = [
        "/proc/self/exe",
        NAME,
        &own,
        request.method,
        request.url,
        request.host,
        &seconds,
        FOR,
        whose,
    ];
    let done = Call::new(words, request.timeout)
        .input(Vec::new())
        .run_raw();
    let answer = |what: String| Error::Answer {
        path: own.clone(),
        what,
    };
    let done = done.map_err(|error| match error {
        proc::Error::Timeout(limit) => answer(late(limit)),
        error => answer(error.to_string()),
    })?;
    let end = done.stdout.iter().position(|&b| b == b'\n');
    let read = end.filter(|_| done.status == 0).and_then(|end| {
        let (status, body) = done.stdout.split_at_checked(end)?;
        Some(Reply {
            status: parse_int(std::str::from_utf8(status).ok()?)?,
            body: body.get(1..)?.to_vec(),
        })
    });
    read.ok_or_else(|| answer("no answer".to_owned()))
}

fn late(time: Duration) -> String {
    let time = general(time.as_secs_f64(), 6);
    format!("no whole answer within {time} s")
}

/// A child of [`ask`]: PATH METHOD URL HOST SECONDS --for WHOSE; the status on a line, then the
/// body as it came.
pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let [path, method, url, host, seconds, ..] = arguments else {
        output::say("usage: unix-http PATH METHOD URL HOST SECONDS --for WHOSE");
        return ExitCode::from(CANNOT_RUN);
    };
    let seconds = parse_float(seconds).and_then(|own| Duration::try_from_secs_f64(own).ok());
    let request = Request {
        method,
        url,
        host,
        timeout: seconds.unwrap_or_default(),
    };
    match call(Path::new(path), request) {
        Ok(reply) => {
            let mut said = format!("{}\n", reply.status).into_bytes();
            said.extend(reply.body);
            output::write_bytes(&said).map_or(ExitCode::from(UNKNOWN), |()| ExitCode::SUCCESS)
        }
        Err(error) => {
            output::say(&format!("unix-http: {error}"));
            ExitCode::from(UNKNOWN)
        }
    }
}

fn is_late(error: &io::Error) -> bool {
    matches!(
        error.kind(),
        io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
    )
}

/// A connection to the socket, never waited for: one whose queue is full is refused.
///
/// The path may be longer than an address holds, and lead into another process's mounts
/// (/proc/PID/root/...): it is opened, and the socket reached by the descriptor's name.
fn open(path: &Path) -> io::Result<UnixStream> {
    let held = OpenOptions::new()
        .read(true)
        .custom_flags(OFlag::O_PATH.bits())
        .open(path)?;
    let address = UnixAddr::new(format!("/proc/self/fd/{}", held.as_raw_fd()).as_str())?;
    let flags = SockFlag::SOCK_CLOEXEC | SockFlag::SOCK_NONBLOCK;
    let socket = socket(AddressFamily::Unix, SockType::Stream, flags, None)?;
    connect(socket.as_raw_fd(), &address)?;
    let stream = UnixStream::from(socket);
    stream.set_nonblocking(false)?;
    Ok(stream)
}

enum Broken {
    Socket(io::Error),
    /// In the words of Python's `http.client`.
    Answer(String),
}

impl From<io::Error> for Broken {
    fn from(error: io::Error) -> Self {
        Broken::Socket(error)
    }
}

fn too_long(what: &str) -> Broken {
    Broken::Answer(format!(
        "LineTooLong('got more than {LINE} bytes when reading {what}')"
    ))
}

fn too_much() -> Broken {
    Broken::Answer(format!("an answer of more than {} MiB", MOST >> 20))
}

struct Wire {
    until: Instant,
    stream: UnixStream,
    read: Vec<u8>,
    /// How much of `read` is used.
    used: usize,
}

impl Wire {
    fn left(&self) -> io::Result<Duration> {
        let left = self.until.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        Ok(left)
    }

    fn send(&mut self, bytes: &[u8]) -> io::Result<()> {
        self.stream.set_write_timeout(Some(self.left()?))?;
        self.stream.write_all(bytes)
    }

    /// Reads more; whether the daemon still talks.
    fn more(&mut self) -> Result<bool, Broken> {
        if self.unread().len() > MOST {
            return Err(too_much());
        }
        let mut buffer = vec![0; 1 << 16];
        let count = loop {
            self.stream.set_read_timeout(Some(self.left()?))?;
            match self.stream.read(&mut buffer) {
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                got => break got?,
            }
        };
        self.read
            .extend_from_slice(buffer.get(..count).unwrap_or_default());
        Ok(count > 0)
    }

    fn unread(&self) -> &[u8] {
        self.read.get(self.used..).unwrap_or_default()
    }

    /// So many bytes, or the fewer there are.
    fn take(&mut self, count: usize) -> Result<Vec<u8>, Broken> {
        while self.unread().len() < count && self.more()? {}
        let bytes: Vec<u8> = self.unread().iter().take(count).copied().collect();
        self.used += bytes.len();
        if self.used > USED {
            self.read.drain(..self.used);
            self.used = 0;
        }
        Ok(bytes)
    }

    /// The next line with its end, as Latin-1; without one where the answer ends in it.
    fn line(&mut self, what: &str) -> Result<String, Broken> {
        let length = loop {
            let end = self.unread().iter().position(|&b| b == b'\n');
            let length = end.map_or(self.unread().len(), |at| at + 1);
            if length > LINE {
                return Err(too_long(what));
            }
            if end.is_some() || !self.more()? {
                break length;
            }
        };
        Ok(self.take(length)?.into_iter().map(char::from).collect())
    }

    fn reply(&mut self) -> Result<Reply, Broken> {
        loop {
            let (version, status) = self.status_line()?;
            let headers = self.headers()?;
            if status == 100 {
                continue;
            }
            if !version.starts_with("HTTP/1.") && version != "HTTP/0.9" {
                let what = format!("UnknownProtocol({})", repr(&version));
                return Err(Broken::Answer(what));
            }
            let body = self.body(status, &headers)?;
            return Ok(Reply { status, body });
        }
    }

    fn status_line(&mut self) -> Result<(String, i64), Broken> {
        let line = self.line("status line")?;
        if line.is_empty() {
            let what = "RemoteDisconnected('Remote end closed connection without response')";
            return Err(Broken::Answer(what.to_owned()));
        }
        let read = match words(&line).as_slice() {
            [version, status, ..] if version.starts_with("HTTP/") => parse_int(status)
                .filter(|status| (100..=999).contains(status))
                .map(|status| ((*version).to_owned(), status)),
            _ => None,
        };
        read.ok_or_else(|| Broken::Answer(format!("BadStatusLine({})", repr(&line))))
    }

    /// The header lines, each its name in lower case and its value.
    fn headers(&mut self) -> Result<Vec<(String, String)>, Broken> {
        let mut found = Vec::new();
        for _ in 0..=HEADERS {
            let line = self.line("header line")?;
            let line = line.trim_end_matches(['\r', '\n']);
            if line.is_empty() {
                return Ok(found);
            }
            if let Some((name, value)) = line.split_once(':') {
                found.push((name.to_lowercase(), strip(value).to_owned()));
            }
        }
        Err(Broken::Answer(format!(
            "HTTPException('got more than {HEADERS} headers')"
        )))
    }

    fn body(&mut self, status: i64, headers: &[(String, String)]) -> Result<Vec<u8>, Broken> {
        let header = |name: &str| {
            let mut all = headers.iter();
            all.find(|(own, _)| own == name).map(|(_, value)| value)
        };
        if header("transfer-encoding").is_some_and(|value| value.to_lowercase() == "chunked") {
            return self.chunks();
        }
        let length = if matches!(status, 100..200 | 204 | 304) {
            Some(0)
        } else {
            header("content-length")
                .and_then(|value| parse_int(value))
                .and_then(|length| usize::try_from(length).ok())
        };
        let Some(length) = length else {
            // The bound of what is read ahead is the body's here.
            while self.more()? {}
            return self.take(usize::MAX);
        };
        let body = self.take(length)?;
        if body.len() > MOST {
            return Err(too_much());
        }
        if body.len() < length {
            return Err(Broken::Answer(format!(
                "IncompleteRead({} bytes read, {} more expected)",
                body.len(),
                length - body.len()
            )));
        }
        Ok(body)
    }

    fn chunks(&mut self) -> Result<Vec<u8>, Broken> {
        let mut body = Vec::new();
        loop {
            let line = self.line("chunk size")?;
            let size = strip(line.split(';').next().unwrap_or_default());
            let size = usize::from_str_radix(size, 16).ok();
            if size == Some(0) {
                while !matches!(self.line("trailer line")?.as_str(), "\r\n" | "\n" | "") {}
                return Ok(body);
            }
            let mut whole = false;
            if let Some(size) = size {
                let chunk = self.take(size)?;
                if chunk.len() == size {
                    body.extend(chunk);
                    if body.len() > MOST {
                        return Err(too_much());
                    }
                    whole = self.take(2)?.len() == 2;
                }
            }
            if !whole {
                let what = format!("IncompleteRead({} bytes read)", body.len());
                return Err(Broken::Answer(what));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use std::os::unix::net::UnixListener;
    use std::thread;

    use super::*;

    /// The answer of a socket that sends a head, then a part again and again.
    fn played(
        name: &str,
        head: &'static [u8],
        part: Vec<u8>,
        pause: Duration,
    ) -> Result<Reply, Error> {
        let path = std::env::temp_dir().join(format!("ct-hosts-{name}-{}", std::process::id()));
        let listener = UnixListener::bind(&path).unwrap();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut going = stream.write_all(head);
            while going.is_ok() {
                thread::sleep(pause);
                going = stream.write_all(&part);
            }
        });
        let request = Request {
            method: "GET",
            url: "/x",
            host: "localhost",
            timeout: Duration::from_secs(1),
        };
        let reply = call(&path, request);
        std::fs::remove_file(&path).unwrap();
        server.join().unwrap();
        reply
    }

    #[test]
    fn a_byte_now_and_then_does_not_hold_the_caller() {
        let head = b"HTTP/1.1 200 OK\r\nContent-Length: 999\r\n\r\n";
        let (began, pause) = (Instant::now(), Duration::from_millis(100));
        let error = played("slow", head, b"x".to_vec(), pause).unwrap_err();
        assert!(error.to_string().ends_with(": no whole answer within 1 s"));
        assert!(began.elapsed() < Duration::from_secs(3));
    }

    #[test]
    fn an_answer_without_end_is_refused() {
        let head = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n";
        let error = played("flood", head, vec![b'x'; 1 << 20], Duration::ZERO).unwrap_err();
        let said = error.to_string();
        // On a slow host its time may end first: either way it ends.
        assert!(
            said.ends_with("more than 64 MiB") || said.ends_with("within 1 s"),
            "{said}"
        );
    }
}
