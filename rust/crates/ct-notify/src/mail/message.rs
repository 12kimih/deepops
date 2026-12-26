//! A mail as it goes over the wire: MIME parts, each in the encoding its bytes need.

use std::fmt::Write as _;

use ct_sys::exits::Failure;
use ct_text::text::lines;

use super::fold::{self, Address};
use crate::base64::base64;
use crate::random::random;

/// The longest line of a part that is sent as it is.
const WIDTH: usize = 78;
/// The bytes a line of base64 stands for.
const BASED: usize = 57;

/// A header that cannot be written.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum BadHeader {
    #[error("Header values may not contain linefeed or carriage return characters")]
    Broken,
    #[error("{0}")]
    Address(String),
    /// This host gave no random bytes for a boundary.
    #[error("{0}")]
    NoBoundary(String),
}

impl From<Failure> for BadHeader {
    fn from(failure: Failure) -> Self {
        BadHeader::NoBoundary(failure.to_string())
    }
}

/// A file that goes with a mail.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Attachment {
    pub name: String,
    /// Its type and subtype: "application/pdf".
    pub kind: String,
    pub data: Vec<u8>,
}

/// A mail to send.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Mail {
    pub subject: String,
    pub sender: String,
    pub recipients: Vec<String>,
    pub text: String,
    /// The same as HTML, "" for none.
    pub page: String,
    pub attachments: Vec<Attachment>,
    /// Its Message-ID, with its <>, for one that may go out twice: the same for both. "" for the
    /// server to give one.
    pub message_id: String,
}

/// A part: its headers, each folded, and its body.
struct Part {
    headers: Vec<String>,
    body: Vec<u8>,
}

impl Part {
    fn text(subtype: &str, text: &str) -> Self {
        let (encoding, body) = encoded(text.as_bytes());
        Part {
            headers: vec![
                format!("Content-Type: text/{subtype}; charset=\"utf-8\""),
                format!("Content-Transfer-Encoding: {encoding}"),
            ],
            body,
        }
    }

    fn file(attachment: &Attachment) -> Result<Self, BadHeader> {
        // A name of ASCII stands in the header as it is, any other one encoded.
        if attachment.name.is_ascii() && is_broken(&format!("{}\"", attachment.name)) {
            return Err(BadHeader::Broken);
        }
        let data = attachment
            .data
            .chunks(BASED)
            .map(|chunk| base64(chunk) + "\n");
        Ok(Part {
            headers: vec![
                format!("Content-Type: {}", attachment.kind),
                "Content-Transfer-Encoding: base64".to_owned(),
                fold::parameter(
                    "Content-Disposition",
                    "attachment",
                    "filename",
                    &attachment.name,
                ),
            ],
            body: data.collect::<String>().into_bytes(),
        }
        .versioned())
    }

    fn versioned(mut self) -> Self {
        self.headers.push(VERSION.to_owned());
        self
    }

    fn bytes(&self) -> Vec<u8> {
        let mut out = (self.headers.join("\n") + "\n\n").into_bytes();
        out.extend_from_slice(&self.body);
        out
    }

    /// Several parts as one of a kind ("mixed"), between boundaries none of them has.
    fn of(kind: &str, parts: &[Part]) -> Result<Self, BadHeader> {
        let parts: Vec<Vec<u8>> = parts.iter().map(Part::bytes).collect();
        let boundary = loop {
            // 19 digits of a number below 2^63.
            let boundary = format!("==============={:019}==", random()? >> 65);
            let line = format!("--{boundary}");
            let clashes = |part: &Vec<u8>| {
                part.windows(line.len())
                    .any(|bytes| bytes == line.as_bytes())
            };
            if !parts.iter().any(clashes) {
                break boundary;
            }
        };
        let mut body = Vec::new();
        for (i, part) in parts.iter().enumerate() {
            let before = if i > 0 { "\n" } else { "" };
            body.extend_from_slice(format!("{before}--{boundary}\n").as_bytes());
            body.extend_from_slice(part);
        }
        body.extend_from_slice(format!("\n--{boundary}--\n").as_bytes());
        let value = format!("multipart/{kind}");
        Ok(Part {
            headers: vec![fold::parameter(
                "Content-Type",
                &value,
                "boundary",
                &boundary,
            )],
            body,
        })
    }
}

const VERSION: &str = "MIME-Version: 1.0";

/// Whether a header's value has a line break in it: what follows one would be a header, or a
/// command to the server, of the value's own.
fn is_broken(value: &str) -> bool {
    lines(value).len() > 1
}

/// The address in a line that may have a name before it, "" where it has none.
pub fn mailbox(line: &str) -> &str {
    Address::read(line).map_or("", |address| address.mailbox)
}

impl Mail {
    /// Whether it can be written: its subject and its ID one line each, its addresses addresses.
    pub fn check(&self) -> Result<(), BadHeader> {
        if is_broken(&self.subject) || is_broken(&self.message_id) {
            return Err(BadHeader::Broken);
        }
        self.addresses().map(drop)
    }

    /// The addresses its headers name, the sender's first.
    pub(super) fn addresses(&self) -> Result<(Address<'_>, Vec<Address<'_>>), BadHeader> {
        if is_broken(&self.sender) || is_broken(&self.recipients.join(", ")) {
            return Err(BadHeader::Broken);
        }
        let read = |text| Address::read(text).map_err(BadHeader::Address);
        let to = self.recipients.iter().map(|text| read(text));
        Ok((read(&self.sender)?, to.collect::<Result<_, _>>()?))
    }

    /// The mail, each line ended by a newline.
    pub fn to_bytes(&self) -> Result<Vec<u8>, BadHeader> {
        self.check()?;
        let (from, to) = self.addresses()?;
        let mut headers = vec![
            fold::text("Subject", &self.subject),
            fold::addresses("From", &[from]),
            fold::addresses("To", &to),
        ];
        if !self.message_id.is_empty() {
            headers.push(format!("Message-ID: {}", self.message_id));
        }
        let mut whole = Part::text("plain", &self.text);
        let mut several = false;
        if !self.page.is_empty() {
            let page = Part::text("html", &self.page).versioned();
            whole = Part::of("alternative", &[whole, page])?;
            several = true;
        }
        if !self.attachments.is_empty() {
            let files = self.attachments.iter().map(Part::file);
            let parts: Result<Vec<Part>, BadHeader> =
                [Ok(whole)].into_iter().chain(files).collect();
            whole = Part::of("mixed", &parts?)?;
            several = true;
        }
        // The version stands where Python's package puts it: after the text's own headers, before
        // those of several parts.
        if several {
            headers.push(VERSION.to_owned());
            headers.append(&mut whole.headers);
        } else {
            headers.append(&mut whole.headers);
            headers.push(VERSION.to_owned());
        }
        whole.headers = headers;
        Ok(whole.bytes())
    }
}

/// A text's lines, as bytes know them.
fn byte_lines(bytes: &[u8]) -> Vec<&[u8]> {
    let mut found = Vec::new();
    let mut rest = bytes;
    while !rest.is_empty() {
        let end = rest.iter().position(|b| matches!(b, b'\n' | b'\r'));
        let (line, tail) = rest.split_at(end.unwrap_or(rest.len()));
        found.push(line);
        rest = tail
            .strip_prefix(b"\r\n")
            .or_else(|| tail.get(1..))
            .unwrap_or_default();
    }
    found
}

/// A text in the encoding that suits it best, and that encoding's name: as it is where its lines
/// are short, else what is shorter for its first lines.
fn encoded(text: &[u8]) -> (&'static str, Vec<u8>) {
    let lines = byte_lines(text);
    let whole = |lines: &[&[u8]]| [lines.join(&b"\n"[..]).as_slice(), b"\n"].concat();
    if lines.iter().all(|line| line.len() <= WIDTH) {
        let name = if text.is_ascii() { "7bit" } else { "8bit" };
        return (name, whole(&lines));
    }
    let first = whole(lines.get(..10).unwrap_or(&lines));
    if quoted(&first).len() > base64(&first).len() + 1 {
        let based = whole(&lines);
        let based = based.chunks(BASED).map(|chunk| base64(chunk) + "\n");
        return ("base64", based.collect::<String>().into_bytes());
    }
    ("quoted-printable", quoted(&whole(&lines)).into_bytes())
}

/// Bytes as quoted-printable, in lines of at most [`WIDTH`].
fn quoted(bytes: &[u8]) -> String {
    let mut out = Vec::new();
    let body = byte_lines(bytes).into_iter().map(|line| {
        let mut out = String::with_capacity(line.len());
        for &b in line {
            match b {
                b' '..=b'<' | b'>'..=b'~' | b'\t' => out.push(char::from(b)),
                b => {
                    let written = write!(out, "={b:02X}");
                    debug_assert!(written.is_ok(), "writing to a String cannot fail");
                }
            }
        }
        out
    });
    for line in body {
        quoted_line(&line, &mut out);
    }
    out.push(String::new());
    out.join("\n")
}

/// Cuts one line that is quoted already, never inside an escape.
fn quoted_line(line: &str, out: &mut Vec<String>) {
    let piece = |from: usize, to: usize| line.get(from..to).unwrap_or_default();
    let is_escape = |at: usize| line.as_bytes().get(at) == Some(&b'=');
    let mut start = 0;
    // The last place a cut line may start at, so that what is left takes a line.
    while start + WIDTH < line.len() {
        let stop = start + WIDTH - 1;
        if is_escape(stop - 2) {
            out.push(piece(start, stop - 1).to_owned());
            start = stop - 2;
        } else if is_escape(stop - 1) {
            out.push(piece(start, stop).to_owned());
            start = stop - 1;
        } else {
            out.push(format!("{}=", piece(start, stop)));
            start = stop;
        }
    }
    let Some(blank) = line.chars().next_back().filter(|c| matches!(c, ' ' | '\t')) else {
        out.push(piece(start, line.len()).to_owned());
        return;
    };
    // A blank at a line's end is quoted, on a line of its own where there is no room.
    let room = (start + WIDTH + 1).saturating_sub(line.len());
    let quoted = format!("={:02X}", u32::from(blank));
    let end = match room {
        3.. => quoted,
        2 => format!("{blank}=\n"),
        _ => format!("=\n{quoted}"),
    };
    out.push(format!("{}{end}", piece(start, line.len() - 1)));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_address_or_name_brings_a_line_of_its_own() {
        let mail = |sender: &str, to: &str, name: &str| Mail {
            sender: sender.to_owned(),
            recipients: vec!["a@example.org".to_owned(), to.to_owned()],
            attachments: vec![Attachment {
                name: name.to_owned(),
                kind: "text/csv".to_owned(),
                data: Vec::new(),
            }],
            ..Mail::default()
        };
        let (own, name) = ("b@example.org", "a.csv");
        assert!(mail(own, own, name).to_bytes().is_ok());
        for bad in [
            "b@example.org\r\nRCPT TO:<c@example.org>",
            "b@example.org\nBcc: c@example.org",
            "Kim\nLee <b@example.org>",
            "b@example.org\r",
            "\nb@example.org",
            "b@example.org\n",
        ] {
            assert!(mail(bad, own, name).to_bytes().is_err(), "from {bad:?}");
            assert!(mail(own, bad, name).to_bytes().is_err(), "to {bad:?}");
        }
        for bad in ["a\nb.csv", "a.csv\n", "a\rb"] {
            let refused = mail(own, own, bad).to_bytes();
            assert_eq!(refused, Err(BadHeader::Broken), "{bad:?}");
        }
    }
}
