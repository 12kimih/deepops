//! A mail's headers in lines of at most 78 characters, what is not ASCII in encoded words
//! (RFC 5322, 2047 and 2231), folded where Python's email package folds them.

use ct_text::text::repr;

use crate::base64::{base64, unbased};

const WIDTH: usize = 78;
/// What an encoded word has around its text: `=?utf-8?b?` and `?=`.
const CHROME: usize = 12;

/// A piece of a header that is not cut but in an encoded word.
#[derive(Debug, Clone, Copy)]
enum Piece<'t> {
    Blank(&'t str),
    /// A word that goes as it is where it is ASCII.
    Word(&'t str),
    /// One that is encoded, too, where it has a character special in an address.
    Text(&'t str),
    /// One that is never encoded.
    Whole(&'t str),
}

/// The lines of a header while it is written.
struct Lines {
    lines: Vec<String>,
    /// Where the last encoded word began in its line: what a next one is joined to.
    encoded: Option<usize>,
}

fn length(text: &str) -> usize {
    text.chars().count()
}

fn is_blank(c: char) -> bool {
    c == ' ' || c == '\t'
}

impl Lines {
    fn new(first: &str) -> Self {
        Lines {
            lines: vec![first.to_owned()],
            encoded: None,
        }
    }

    fn last(&mut self) -> &mut String {
        if self.lines.is_empty() {
            self.lines.push(String::new());
        }
        let end = self.lines.len() - 1;
        #[expect(
            clippy::indexing_slicing,
            reason = "a line was just put there if there was none"
        )]
        &mut self.lines[end]
    }

    fn room(&mut self) -> usize {
        WIDTH.saturating_sub(length(self.last()))
    }

    /// Takes the blank off the end of the last line, "" where there is none.
    fn steal(&mut self) -> String {
        let last = self.last();
        let blank = last.chars().next_back().filter(|&c| is_blank(c));
        if blank.is_some() {
            last.pop();
        }
        blank.map(String::from).unwrap_or_default()
    }

    /// Puts a text on the last line, or whole on a new one; whether it found a place.
    fn place(&mut self, text: &str) -> bool {
        if length(text) <= self.room() {
            self.last().push_str(text);
            return true;
        }
        if length(text) < WIDTH {
            let blank = self.steal();
            if !blank.is_empty() || text.starts_with(is_blank) {
                self.lines.push(blank + text);
                self.encoded = None;
                return true;
            }
        }
        false
    }

    fn piece(&mut self, piece: Piece<'_>) {
        const SPECIAL: &str = "()<>@,:;.\\\"[]";
        let (text, encode) = match piece {
            Piece::Blank(text) => (text, false),
            Piece::Word(text) => (text, !goes_as_it_is(text)),
            Piece::Text(text) => {
                let special = text.contains(|c| SPECIAL.contains(c));
                (text, special || !text.is_ascii())
            }
            Piece::Whole(text) => {
                if !self.place(text) {
                    let blank = self.steal();
                    if blank.is_empty() {
                        self.last().push_str(text);
                    } else {
                        self.lines.push(blank + text);
                    }
                }
                return;
            }
        };
        // What finds no line of its own is cut in encoded words, ASCII or not.
        if encode || !self.place(text) {
            self.encode(text);
        }
    }

    /// Puts a text in encoded words, joined with the one before it on the line.
    fn encode(&mut self, text: &str) {
        let mut text = text.to_owned();
        if let Some(start) = self.encoded {
            let line = self.last();
            let tail = line.split_off(start.min(line.len()));
            text = understood(&tail) + &text;
        }
        // Blanks at the ends join what is not encoded.
        if text.starts_with(is_blank) {
            let blank = text.remove(0);
            if self.room() == 0 {
                let stolen = self.steal();
                self.lines.push(stolen);
            }
            self.last().push(blank);
        }
        let trail = text.chars().next_back().filter(|&c| is_blank(c));
        if trail.is_some() {
            text.pop();
        }
        // Python keeps the place in the line before where the word goes to a new one; what is
        // joined to the next word is then nothing, or an odd end.
        let mut start = self.encoded.unwrap_or(self.last().len());
        let mut rest = text.as_str();
        while !rest.is_empty() {
            let room = self.room();
            if room <= CHROME {
                self.lines.push(" ".to_owned());
                continue;
            }
            let mut taken = characters(rest, room - CHROME);
            while taken > 0 && length(&encoded_word(rest.get(..taken).unwrap_or_default())) > room {
                let part = rest.get(..taken).unwrap_or_default();
                taken = part.char_indices().next_back().map_or(0, |(at, _)| at);
            }
            let (part, tail) = rest.split_at(taken);
            self.last().push_str(&encoded_word(part));
            rest = tail;
            if !rest.is_empty() {
                self.lines.push(" ".to_owned());
                start = 1;
            }
        }
        if let Some(blank) = trail {
            self.last().push(blank);
        }
        self.encoded = Some(start);
    }

    fn done(self) -> String {
        self.lines.join("\n")
    }
}

/// The bytes of so many characters of a text, or of all it has.
fn characters(text: &str, most: usize) -> usize {
    text.char_indices()
        .nth(most)
        .map_or(text.len(), |(at, _)| at)
}

/// A piece of a header as it reads, its encoded words undone.
fn understood(text: &str) -> String {
    let mut out = String::new();
    let mut blank = "";
    let mut after_encoded = false;
    for (is_blank, piece) in cut(text) {
        if is_blank {
            blank = piece;
            continue;
        }
        let said = undone(piece);
        // The blanks between two encoded words are none of the text's.
        if !(after_encoded && said.is_some()) {
            out.push_str(blank);
        }
        blank = "";
        after_encoded = said.is_some();
        out.push_str(&said.unwrap_or_else(|| piece.to_owned()));
    }
    out + blank
}

/// The text of one encoded word of ours; None for any other word.
fn undone(word: &str) -> Option<String> {
    let inside = word.strip_prefix("=?utf-8?")?.strip_suffix("?=")?;
    let bytes = if let Some(based) = inside.strip_prefix("b?") {
        unbased(based)?
    } else {
        let mut bytes = Vec::new();
        let mut quoted = inside.strip_prefix("q?")?.bytes();
        while let Some(b) = quoted.next() {
            bytes.push(match b {
                b'_' => b' ',
                b'=' => {
                    let digits = [quoted.next()?, quoted.next()?];
                    u8::from_str_radix(str::from_utf8(&digits).ok()?, 16).ok()?
                }
                b => b,
            });
        }
        bytes
    };
    String::from_utf8(bytes).ok()
}

/// `=?utf-8?q?...?=`, or with base64 where that is shorter by more than a little.
fn encoded_word(text: &str) -> String {
    let plain = |b: u8| b.is_ascii_alphanumeric() || b"-!*+/".contains(&b);
    let quoted: String = text
        .bytes()
        .map(|b| match b {
            b' ' => "_".to_owned(),
            b if plain(b) => char::from(b).to_string(),
            b => format!("={b:02X}"),
        })
        .collect();
    let based = base64(text.as_bytes());
    if quoted.len() < based.len() + 5 {
        format!("=?utf-8?q?{quoted}?=")
    } else {
        format!("=?utf-8?b?{based}?=")
    }
}

/// Whether nothing of a text needs an encoded word.
fn goes_as_it_is(text: &str) -> bool {
    text.is_ascii() && !text.contains(['\n', '\r'])
}

/// A text cut between its words and the blanks between them.
fn cut(text: &str) -> impl Iterator<Item = (bool, &str)> {
    let mut rest = text;
    std::iter::from_fn(move || {
        let blank = is_blank(rest.chars().next()?);
        let end = rest.find(|c| is_blank(c) != blank).unwrap_or(rest.len());
        let (piece, tail) = rest.split_at(end);
        rest = tail;
        Some((blank, piece))
    })
}

/// A header of free text (a subject).
pub(super) fn text(name: &str, value: &str) -> String {
    if value.is_empty() {
        return format!("{name}:");
    }
    let mut lines = Lines::new(&format!("{name}: "));
    if !goes_as_it_is(value) || !lines.place(value) {
        for (blank, piece) in cut(value) {
            lines.piece(if blank {
                Piece::Blank(piece)
            } else {
                Piece::Word(piece)
            });
        }
    }
    lines.done()
}

/// One address of a header.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Address<'t> {
    /// As it is written.
    whole: &'t str,
    /// The name before the address, its quotes off.
    name: String,
    is_quoted: bool,
    /// What follows the name.
    rest: &'t str,
    /// The address itself, without `<` and `>`.
    pub(super) mailbox: &'t str,
}

impl<'t> Address<'t> {
    /// `address`, `<address>`, `Name <address>` or `"Name" <address>`; why for anything else.
    pub(super) fn read(text: &'t str) -> Result<Self, String> {
        let wrong = || format!("{} is no mail address", repr(text));
        let start = text.rfind('<');
        let (name, rest) = text.split_at(start.unwrap_or(0));
        let address = match start {
            Some(_) => rest
                .strip_prefix('<')
                .and_then(|rest| rest.strip_suffix('>')),
            None => Some(rest),
        };
        let address = address.map(str::trim).filter(|address| {
            address.is_ascii() && !address.contains([' ', '\t', ',', '<', '>', '"', '(', ')', ';'])
        });
        let named = name.trim();
        let quoted = named
            .strip_prefix('"')
            .and_then(|name| name.strip_suffix('"'));
        if quoted.is_none() && named.contains(['"', ',', '<', '>', '(', ')', ';', ':', '@']) {
            return Err(wrong());
        }
        Ok(Address {
            whole: text,
            name: quoted
                .unwrap_or(named)
                .replace("\\\"", "\"")
                .replace("\\\\", "\\"),
            is_quoted: quoted.is_some(),
            rest: text.get(name.trim_end().len()..).unwrap_or_default(),
            mailbox: address.ok_or_else(wrong)?,
        })
    }

    fn put(&self, lines: &mut Lines, lead: &'t str) {
        if self.whole.is_ascii() {
            lines.piece(Piece::Whole(&format!("{lead}{}", self.whole)));
            return;
        }
        // Whole on a line where it fits one, else its words where they fall.
        let mut alone = Lines::new("");
        self.words(&mut alone, lead);
        if let [line] = alone.lines.as_slice() {
            if length(line) > lines.room() {
                let blank = lines.steal();
                lines.lines.push(blank);
            }
            lines.last().push_str(line);
        } else {
            self.words(lines, lead);
        }
    }

    fn words(&self, lines: &mut Lines, lead: &str) {
        if !lead.is_empty() {
            lines.piece(Piece::Blank(lead));
        }
        for (blank, piece) in cut(&self.name) {
            lines.piece(match (blank, self.is_quoted) {
                (true, _) => Piece::Blank(piece),
                (false, true) => Piece::Text(piece),
                (false, false) => Piece::Word(piece),
            });
        }
        let address = self.rest.trim_start_matches(is_blank);
        let blank = self.rest.len() - address.len();
        if blank > 0 {
            lines.piece(Piece::Blank(self.rest.get(..blank).unwrap_or_default()));
        }
        lines.piece(Piece::Whole(address));
    }
}

/// A header of addresses.
pub(super) fn addresses(name: &str, addresses: &[Address<'_>]) -> String {
    let whole: Vec<&str> = addresses.iter().map(|address| address.whole).collect();
    let whole = whole.join(", ");
    if whole.is_empty() {
        return format!("{name}:");
    }
    let mut lines = Lines::new(&format!("{name}: "));
    if whole.is_ascii() && lines.place(&whole) {
        return lines.done();
    }
    let each = |lines: &mut Lines| {
        for (i, address) in addresses.iter().enumerate() {
            if i > 0 {
                // BUG(port): beside a name that is not ASCII, a comma that finds its line full becomes
                // an encoded word, which parts no addresses: the header names one recipient less.
                // The envelope has them all.
                lines.piece(if whole.is_ascii() {
                    Piece::Whole(",")
                } else {
                    Piece::Word(",")
                });
            }
            address.put(lines, if i > 0 { " " } else { "" });
        }
    };
    let mut alone = Lines::new("");
    each(&mut alone);
    match alone.lines.as_slice() {
        [line] if !whole.is_ascii() => {
            if length(line) > lines.room() {
                let blank = lines.steal();
                lines.lines.push(blank);
            }
            lines.last().push_str(line);
        }
        _ => each(&mut lines),
    }
    lines.done()
}

/// A header with parameters: a type with its boundary, a disposition with its file's name.
pub(super) fn parameter(name: &str, value: &str, key: &str, given: &str) -> String {
    let quoted = given.replace('\\', "\\\\").replace('"', "\\\"");
    let encoded = |text: &str| -> String {
        let plain = |b: u8| b.is_ascii_alphanumeric() || b"_.-~".contains(&b);
        text.bytes()
            .map(|b| {
                if plain(b) {
                    char::from(b).to_string()
                } else {
                    format!("%{b:02X}")
                }
            })
            .collect()
    };
    let own = if given.is_ascii() {
        format!("{key}=\"{quoted}\"")
    } else {
        format!("{key}*=utf-8''{}", encoded(given))
    };
    let head = format!("{name}: {value};");
    let whole = format!("{head} {own}");
    if length(&whole) <= WIDTH {
        return whole;
    }
    if length(&own) + 2 <= WIDTH {
        return format!("{head}\n {own}");
    }
    // Too long for a line: in sections, each of which says its number.
    let charset = if given.is_ascii() {
        "us-ascii"
    } else {
        "utf-8"
    };
    let mut chrome = format!("{charset}''");
    let mut lines = vec![head];
    let (mut rest, mut section) = (given, 0);
    while !rest.is_empty() {
        let around = length(key) + section.to_string().len() + 3 + chrome.len();
        let most = WIDTH.saturating_sub(around + 2);
        let mut taken = characters(rest, most);
        while encoded(rest.get(..taken).unwrap_or_default()).len() > most {
            let part = rest.get(..taken).unwrap_or_default();
            taken = part.char_indices().next_back().map_or(0, |(at, _)| at);
        }
        let (part, tail) = rest.split_at(taken);
        let more = if tail.is_empty() { "" } else { ";" };
        lines.push(format!(" {key}*{section}*={chrome}{}{more}", encoded(part)));
        chrome.clear();
        section += 1;
        rest = tail;
    }
    lines.join("\n")
}
