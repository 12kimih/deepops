//! A mail handed to a server by SMTP (RFC 5321), under TLS where the site's server has it.

use std::collections::BTreeMap;
use std::fs;
use std::io::{self, BufRead as _, BufReader, Read, Write};
use std::net::TcpStream;
use std::time::Duration;

use ct_sys::exits::{Failure, numbered};
use ct_text::text::strip;
use ct_web::tls::{Secure, connect};

use super::message::{BadHeader, Mail};
use super::{Security, Smtp};
use crate::base64::base64;

/// How long each step may take.
const TIMEOUT: Duration = Duration::from_secs(60);
/// The longest line a server may answer.
const LONGEST: usize = 8192;
/// The most bytes of one answer, all its lines: the longest a server gives (its features) are a
/// few hundred, and one that never ends its answer would fill the memory.
const ANSWER: usize = 65536;
/// The most times a server may ask on during a login.
const CHALLENGES: usize = 5;

/// Why a mail was not sent.
#[derive(Debug, thiserror::Error)]
pub enum SendError {
    #[error("{0}")]
    Unmade(#[from] BadHeader),
    /// No connection, or one that ended.
    #[error("{0}")]
    Lost(String),
    /// The server refused a step.
    #[error("{0}")]
    Answered(Reply),
    /// It refused the sender.
    #[error("{}", refused_sender(.0, .1))]
    Sender(Reply, String),
    /// It refused every recipient: nothing was sent.
    #[error("{}", refused_all(.0))]
    Recipients(Vec<Refusal>),
    /// It lacks what the site's setting asks for.
    #[error("{0}")]
    Unable(&'static str),
    /// It had the mail, or part of it, and did not say whether it took it: with what came instead.
    /// After every other error the mail did not go.
    #[error("the mail server did not say whether it took the mail ({0})")]
    Unknown(String),
}

impl SendError {
    /// What an error means once the server is being given the mail: only its own no says that it
    /// did not take it, not a connection that ended nor an answer that says nothing.
    fn of_the_mail(self) -> Self {
        let kind = match &self {
            SendError::Lost(_) => "SMTPServerDisconnected",
            SendError::Unable(_) => "SMTPResponseException",
            SendError::Answered(reply) if reply.code < 0 => "SMTPDataError",
            SendError::Sender(reply, _) if reply.code < 0 => "SMTPSenderRefused",
            _ => return self,
        };
        SendError::Unknown(format!("{kind}: {self}"))
    }
}

impl From<SendError> for Failure {
    fn from(error: SendError) -> Self {
        Failure::NoAnswer(error.to_string())
    }
}

/// What a server answered: its code, -1 for one without, and its words.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reply {
    code: i32,
    said: Vec<u8>,
}

impl Reply {
    pub fn new(code: i32, said: &[u8]) -> Self {
        Reply {
            code,
            said: said.to_vec(),
        }
    }

    pub fn code(&self) -> i32 {
        self.code
    }

    /// Its words, as they came.
    pub fn said(&self) -> &[u8] {
        &self.said
    }

    fn is_positive(&self) -> bool {
        (200..300).contains(&self.code)
    }

    /// The code and the words, as an error shows them.
    fn shown(&self) -> String {
        format!("{}, {}", self.code, bytes_shown(&self.said))
    }
}

impl std::fmt::Display for Reply {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "({})", self.shown())
    }
}

/// The server took a mail, but not for these recipients: for whoever sent it to say, once it has
/// noted what went out.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("the mail server refused {}; the others have the mail", refused_some(.0))]
pub struct Refused(pub Vec<Refusal>);

impl From<Refused> for Failure {
    fn from(refused: Refused) -> Self {
        Failure::NoAnswer(refused.to_string())
    }
}

/// A recipient the server refused.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Refusal {
    pub address: String,
    pub reply: Reply,
}

fn refused_sender(reply: &Reply, sender: &str) -> String {
    format!("({}, {})", reply.shown(), ct_text::text::repr(sender))
}

fn refused_all(refused: &[Refusal]) -> String {
    let one = |r: &Refusal| format!("{}: {}", ct_text::text::repr(&r.address), r.reply);
    format!(
        "{{{}}}",
        refused.iter().map(one).collect::<Vec<_>>().join(", ")
    )
}

/// Each recipient once, by the last the server said of it.
fn refused_some(refused: &[Refusal]) -> String {
    let refused = refused.iter().map(|r| (r.address.as_str(), &r.reply));
    let said = refused
        .collect::<BTreeMap<_, _>>()
        .into_iter()
        .map(|(who, reply)| {
            let words = String::from_utf8_lossy(&reply.said);
            format!("{who} ({} {words})", reply.code)
        });
    said.collect::<Vec<_>>().join(", ")
}

/// Bytes as Python shows them: b'...'.
fn bytes_shown(bytes: &[u8]) -> String {
    let quote = if bytes.contains(&b'\'') && !bytes.contains(&b'"') {
        '"'
    } else {
        '\''
    };
    let one = |&b: &u8| match b {
        b'\\' => "\\\\".to_owned(),
        b'\n' => "\\n".to_owned(),
        b'\r' => "\\r".to_owned(),
        b'\t' => "\\t".to_owned(),
        b if char::from(b) == quote => format!("\\{quote}"),
        b' '..=b'~' => char::from(b).to_string(),
        b => format!("\\x{b:02x}"),
    };
    let inside: String = bytes.iter().map(one).collect();
    format!("b{quote}{inside}{quote}")
}

/// The connection, plain or private.
enum Stream {
    Plain(TcpStream),
    Private(Box<Secure>),
}

impl Read for Stream {
    fn read(&mut self, into: &mut [u8]) -> io::Result<usize> {
        match self {
            Stream::Plain(stream) => stream.read(into),
            Stream::Private(stream) => stream.read(into),
        }
    }
}

impl Write for Stream {
    fn write(&mut self, from: &[u8]) -> io::Result<usize> {
        match self {
            Stream::Plain(stream) => stream.write(from),
            Stream::Private(stream) => stream.write(from),
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        match self {
            Stream::Plain(stream) => stream.flush(),
            Stream::Private(stream) => stream.flush(),
        }
    }
}

struct Session {
    stream: BufReader<Stream>,
    /// What the server said it has, by its name in lower case; None before it was asked.
    has: Option<BTreeMap<String, String>>,
    /// The server said it closes, or cannot be understood any more.
    closed: bool,
}

impl Session {
    fn over(stream: Stream) -> Self {
        Session {
            stream: BufReader::new(stream),
            has: None,
            closed: false,
        }
    }

    fn put(&mut self, bytes: &[u8]) -> Result<(), SendError> {
        let stream = self.stream.get_mut();
        let sent = stream.write_all(bytes).and_then(|()| stream.flush());
        // Python says no more of it.
        sent.or(Err(SendError::Lost("Server not connected".to_owned())))
    }

    fn reply(&mut self) -> Result<Reply, SendError> {
        const CLOSED: &str = "Connection unexpectedly closed";
        let mut said: Vec<Vec<u8>> = Vec::new();
        let mut left = ANSWER;
        let code = loop {
            let mut line = Vec::new();
            let mut limited = (&mut self.stream).take(LONGEST as u64 + 1);
            let read = limited.read_until(b'\n', &mut line);
            if let Err(error) = read {
                self.closed = true;
                let why = match error.kind() {
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut => "timed out".to_owned(),
                    _ => numbered(&error),
                };
                return Err(SendError::Lost(format!("{CLOSED}: {why}")));
            }
            let Some(rest) = left.checked_sub(line.len()) else {
                self.closed = true;
                let why = format!("its answer is longer than {ANSWER} bytes");
                return Err(SendError::Lost(format!("{CLOSED}: {why}")));
            };
            left = rest;
            if line.is_empty() {
                self.closed = true;
                return Err(SendError::Lost(CLOSED.to_owned()));
            }
            if line.len() > LONGEST {
                self.closed = true;
                return Err(SendError::Unable("(500, 'Line too long.')"));
            }
            let blank = |b: &u8| matches!(b, b' ' | b'\t' | b'\r' | b'\n');
            let words = line.get(4..).unwrap_or_default();
            let start = words.iter().position(|b| !blank(b)).unwrap_or(words.len());
            let end = words
                .iter()
                .rposition(|b| !blank(b))
                .map_or(start, |at| at + 1);
            said.push(words.get(start..end).unwrap_or_default().to_vec());
            let code = line.get(..3).and_then(|code| str::from_utf8(code).ok());
            let Some(code) = code.and_then(|code| code.parse::<i32>().ok()) else {
                break -1;
            };
            if line.get(3) != Some(&b'-') {
                break code;
            }
        };
        Ok(Reply {
            code,
            said: said.join(&b'\n'),
        })
    }

    fn ask(&mut self, line: &str) -> Result<Reply, SendError> {
        self.put(format!("{line}\r\n").as_bytes())?;
        self.reply()
    }

    /// Greets the server once, and learns what it has.
    fn greet(&mut self) -> Result<(), SendError> {
        if self.has.is_some() {
            return Ok(());
        }
        let own = own_name(self.stream.get_ref());
        let mut has = BTreeMap::new();
        let reply = self.ask(&format!("ehlo {own}"))?;
        if reply.code == 250 {
            let said = String::from_utf8_lossy(&reply.said).into_owned();
            for line in said.split('\n').skip(1) {
                let (name, values) = line.split_once([' ', '=']).unwrap_or((line, ""));
                let values = strip(values);
                has.entry(name.to_lowercase())
                    .and_modify(|own: &mut String| {
                        own.push(' ');
                        own.push_str(values);
                    })
                    .or_insert_with(|| values.to_owned());
            }
        } else if !reply.is_positive() {
            let reply = self.ask(&format!("helo {own}"))?;
            if !reply.is_positive() {
                return Err(SendError::Answered(reply));
            }
        }
        self.has = Some(has);
        Ok(())
    }

    fn has(&self, name: &str) -> Option<&str> {
        self.has.as_ref()?.get(name).map(String::as_str)
    }

    /// Asks the server to go on under TLS.
    fn before_tls(&mut self) -> Result<(), SendError> {
        self.greet()?;
        if self.has("starttls").is_none() {
            return Err(SendError::Unable(
                "STARTTLS extension not supported by server.",
            ));
        }
        let reply = self.ask("STARTTLS")?;
        if reply.code == 220 {
            Ok(())
        } else {
            Err(SendError::Answered(reply))
        }
    }

    /// Logs in by the first way of ours the server has.
    fn login(&mut self, user: &str, password: &str) -> Result<(), SendError> {
        self.greet()?;
        let Some(ways) = self.has("auth").map(str::to_owned) else {
            return Err(SendError::Unable(
                "SMTP AUTH extension not supported by server.",
            ));
        };
        let has = |name: &str| ways.split(' ').any(|way| way == name);
        let mut last = SendError::Unable("No suitable authentication method found.");
        let whole = format!("\0{user}\0{password}");
        let plain: &[&str] = &[&whole];
        for (way, answers) in [("PLAIN", plain), ("LOGIN", &[user, password])] {
            if !has(way) {
                continue;
            }
            let answer = |i: usize| {
                answers
                    .get(i)
                    .or(answers.last())
                    .copied()
                    .unwrap_or_default()
            };
            let first = base64(answer(0).as_bytes());
            let mut reply = self.ask(&format!("AUTH {way} {first}"))?;
            for i in 1..=CHALLENGES {
                if reply.code != 334 {
                    break;
                }
                reply = self.ask(&base64(answer(i).as_bytes()))?;
            }
            if matches!(reply.code, 235 | 503) {
                return Ok(());
            }
            last = SendError::Answered(reply);
        }
        Err(last)
    }

    fn deliver(&mut self, mail: &Mail) -> Result<Vec<Refusal>, SendError> {
        self.greet()?;
        self.give(mail).map_err(SendError::of_the_mail)
    }

    fn give(&mut self, mail: &Mail) -> Result<Vec<Refusal>, SendError> {
        let (sender, recipients) = mail.addresses()?;
        let mut bytes = Vec::new();
        for line in mail.to_bytes()?.split_inclusive(|&b| b == b'\n') {
            bytes.extend_from_slice(line.strip_suffix(b"\n").unwrap_or(line));
            bytes.extend_from_slice(b"\r\n");
        }
        let size = match self.has("size") {
            Some(_) => format!(" size={}", bytes.len()),
            None => String::new(),
        };
        let from = sender.mailbox;
        let reply = self.ask(&format!("mail FROM:<{from}>{size}"))?;
        if reply.code != 250 {
            self.reset(&reply);
            return Err(SendError::Sender(reply, from.to_owned()));
        }
        let mut refused: Vec<Refusal> = Vec::new();
        for recipient in &recipients {
            let address = recipient.mailbox.to_owned();
            let reply = self.ask(&format!("rcpt TO:<{address}>"))?;
            let gone = reply.code == 421;
            if !matches!(reply.code, 250 | 251) {
                refused.push(Refusal { address, reply });
            }
            if gone {
                self.closed = true;
                return Err(SendError::Recipients(refused));
            }
        }
        if refused.len() == recipients.len() {
            _ = self.ask("rset");
            return Err(SendError::Recipients(refused));
        }
        let reply = self.ask("data")?;
        if reply.code != 354 {
            return Err(SendError::Answered(reply));
        }
        // A line of a dot alone ends the mail, so one that begins with a dot has another put before.
        let mut whole = Vec::with_capacity(bytes.len() + 5);
        for line in bytes.split_inclusive(|&b| b == b'\n') {
            if line.starts_with(b".") {
                whole.push(b'.');
            }
            whole.extend_from_slice(line);
        }
        whole.extend_from_slice(b".\r\n");
        self.put(&whole)?;
        let reply = self.reply()?;
        if reply.code != 250 {
            self.reset(&reply);
            return Err(SendError::Answered(reply));
        }
        Ok(refused)
    }

    /// Takes the mail back after a refusal, unless the server is closing.
    fn reset(&mut self, refusal: &Reply) {
        if refusal.code == 421 {
            self.closed = true;
        } else {
            // The refusal is what counts, not what comes of this.
            _ = self.ask("rset");
        }
    }
}

/// The name this host greets with: its own where that is a full one, else its address.
fn own_name(stream: &Stream) -> String {
    let name = fs::read_to_string("/proc/sys/kernel/hostname").unwrap_or_default();
    let name = name.trim();
    if name.contains('.') {
        return name.to_owned();
    }
    let address = match stream {
        Stream::Plain(stream) => stream.local_addr().ok(),
        Stream::Private(stream) => stream.local_address(),
    };
    address.map_or_else(|| "[127.0.0.1]".to_owned(), |own| format!("[{}]", own.ip()))
}

/// Hands a mail to the server; the recipients it refused, when it took the mail for others: the
/// caller says so ([`Refused`]) once it has noted what went out.
#[must_use = "some recipients may have got nothing"]
pub fn send(smtp: &Smtp, mail: &Mail) -> Result<Vec<Refusal>, SendError> {
    let lost = |error: &dyn std::fmt::Display| SendError::Lost(error.to_string());
    let plain = connect(&smtp.host, smtp.port, TIMEOUT).map_err(|error| lost(&error))?;
    let private = |stream| Secure::over(stream, &smtp.host).map(|s| Stream::Private(Box::new(s)));
    let stream = match smtp.security {
        Security::Ssl => private(plain).map_err(|error| lost(&error))?,
        Security::StartTls | Security::None => Stream::Plain(plain),
    };
    let mut session = Session::over(stream);
    let greeting = session.reply()?;
    if greeting.code != 220 {
        return Err(SendError::Answered(greeting));
    }
    if smtp.security == Security::StartTls {
        if let Err(error) = session.before_tls() {
            _ = session.ask("QUIT");
            return Err(error);
        }
        // Nothing the server said before counts after: it is greeted anew.
        if let Stream::Plain(plain) = session.stream.into_inner() {
            session = Session::over(private(plain).map_err(|error| lost(&error))?);
        } else {
            return Err(SendError::Unable("STARTTLS on a private connection"));
        }
    }
    let logged_in = if smtp.user.is_empty() {
        Ok(())
    } else {
        session.login(&smtp.user, &smtp.password)
    };
    let done = logged_in.and_then(|()| session.deliver(mail));
    // The end is said whatever came before; a server that has gone needs none.
    if session.closed {
        return done;
    }
    // A goodbye that fails says nothing of the mail.
    _ = session.ask("QUIT");
    done
}
