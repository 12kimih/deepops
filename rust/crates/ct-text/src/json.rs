//! JSON as Python's `json` reads and writes it, its error messages included.
//!
//! A reply is read once into [`Json`], only the fields asked for, and turned into a program's
//! own types at once. Python tells a missing key from a null and an integer from a float, and
//! the programs word their errors by that, so the value type keeps all of it.

use std::collections::HashMap;
use std::fmt::Write as _;
use std::sync::Arc;

use crate::map::LeftOut;
pub use crate::map::Map;
use crate::number;

#[derive(Debug, Clone, PartialEq, Default)]
pub enum Json {
    #[default]
    Null,
    Bool(bool),
    Int(i64),
    /// An integer past 64 bits, its digits as written.
    Big(String),
    Float(f64),
    Str(String),
    List(Vec<Json>),
    Map(Map),
}

/// Nesting past this is refused, where Python stops with a `RecursionError`.
const DEPTH: usize = 900;

/// Where and why a text is no JSON, in Python's words.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{what}: line {line} column {column} (char {at})")]
pub struct Error {
    pub what: String,
    pub line: usize,
    pub column: usize,
    /// The place in characters, from 0.
    pub at: usize,
}

/// A list of records inside a reply, of which only some fields are wanted.
#[derive(Debug, Clone, Copy)]
pub struct Records<'a> {
    /// The key of the list in the reply's object.
    pub list: &'a str,
    pub fields: &'a [&'a str],
}

/// The value a JSON text holds (`json.loads`).
pub fn parse(text: &str) -> Result<Json, Error> {
    Reader::new(text).whole(None)
}

/// The same, keeping of each record in `records.list` only `records.fields`. A reply of
/// Slurm's is mostly fields nobody reads; they are checked and passed over.
pub fn parse_records(text: &str, records: Records<'_>) -> Result<Json, Error> {
    Reader::new(text).whole(Some(records))
}

/// What of a value to keep.
#[derive(Clone, Copy)]
enum Keep<'a> {
    All,
    Nothing,
    /// An object with the list of records in it.
    Reply(Records<'a>),
    /// The list of records.
    List(&'a [&'a str]),
    /// One record.
    Record(&'a [&'a str]),
}

impl<'a> Keep<'a> {
    fn of_key(self, key: &str) -> Keep<'a> {
        match self {
            Keep::Reply(records) if records.list == key => Keep::List(records.fields),
            Keep::Record(fields) if !fields.contains(&key) => Keep::Nothing,
            Keep::Nothing => Keep::Nothing,
            _ => Keep::All,
        }
    }

    fn of_item(self) -> Keep<'a> {
        match self {
            Keep::List(fields) => Keep::Record(fields),
            Keep::Nothing => Keep::Nothing,
            _ => Keep::All,
        }
    }
}

struct Reader<'t> {
    text: &'t str,
    bytes: &'t [u8],
    at: usize,
    depth: usize,
    /// The keys met, each kept once for all the objects that have it.
    keys: HashMap<&'t str, Arc<str>>,
    /// The lists of names passed over in records (`Records`), each kept once.
    left_out: Vec<LeftOut>,
}

const QUOTED_NAME: &str = "Expecting property name enclosed in double quotes";

impl<'t> Reader<'t> {
    fn new(text: &'t str) -> Self {
        Reader {
            text,
            bytes: text.as_bytes(),
            at: 0,
            depth: 0,
            keys: HashMap::new(),
            left_out: Vec::new(),
        }
    }

    fn error<T>(&self, what: impl Into<String>, at: usize) -> Result<T, Error> {
        let before = self.text.get(..at).unwrap_or(self.text);
        let last_line = before.rsplit('\n').next().unwrap_or_default();
        Err(Error {
            what: what.into(),
            line: before.matches('\n').count() + 1,
            column: last_line.chars().count() + 1,
            at: before.chars().count(),
        })
    }

    fn next(&self) -> Option<u8> {
        self.bytes.get(self.at).copied()
    }

    fn skip_space(&mut self) {
        while matches!(self.next(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.at += 1;
        }
    }

    fn whole(mut self, records: Option<Records<'_>>) -> Result<Json, Error> {
        if self.text.starts_with('\u{feff}') {
            return self.error("Unexpected UTF-8 BOM (decode using utf-8-sig)", 0);
        }
        self.skip_space();
        let value = self.value(records.map_or(Keep::All, Keep::Reply))?;
        self.skip_space();
        if self.at < self.bytes.len() {
            return self.error("Extra data", self.at);
        }
        Ok(value)
    }

    fn word(&mut self, word: &str, value: Json) -> Option<Json> {
        let rest = self.bytes.get(self.at..)?;
        if !rest.starts_with(word.as_bytes()) {
            return None;
        }
        self.at += word.len();
        Some(value)
    }

    fn value(&mut self, keep: Keep<'_>) -> Result<Json, Error> {
        let start = self.at;
        let word = match self.next() {
            Some(b'"') => {
                self.at += 1;
                return self.string(!matches!(keep, Keep::Nothing)).map(Json::Str);
            }
            Some(b'{') => return self.nested(keep, Self::object),
            Some(b'[') => return self.nested(keep, Self::list),
            Some(b'n') => self.word("null", Json::Null),
            Some(b't') => self.word("true", Json::Bool(true)),
            Some(b'f') => self.word("false", Json::Bool(false)),
            Some(b'N') => self.word("NaN", Json::Float(f64::NAN)),
            Some(b'I') => self.word("Infinity", Json::Float(f64::INFINITY)),
            Some(b'-') if self.bytes.get(start + 1) == Some(&b'I') => {
                self.word("-Infinity", Json::Float(f64::NEG_INFINITY))
            }
            Some(b'-' | b'0'..=b'9') => self.number(),
            _ => None,
        };
        word.map_or_else(|| self.error("Expecting value", start), Ok)
    }

    fn nested(
        &mut self,
        keep: Keep<'_>,
        read: fn(&mut Self, Keep<'_>) -> Result<Json, Error>,
    ) -> Result<Json, Error> {
        if self.depth == DEPTH {
            return self.error("Nested too deeply", self.at);
        }
        self.depth += 1;
        self.at += 1;
        let value = read(self, keep);
        self.depth -= 1;
        value
    }

    fn digits(&mut self) -> usize {
        let start = self.at;
        while matches!(self.next(), Some(b'0'..=b'9')) {
            self.at += 1;
        }
        self.at - start
    }

    /// A number, or None where the text has only a sign. A part that is not whole (`1.`, `1e`)
    /// is left for the reader to stumble on, as Python leaves it.
    fn number(&mut self) -> Option<Json> {
        let start = self.at;
        if self.next() == Some(b'-') {
            self.at += 1;
        }
        if self.next() == Some(b'0') {
            self.at += 1;
        } else if self.digits() == 0 {
            self.at = start;
            return None;
        }
        let whole = self.at;
        if self.next() == Some(b'.') {
            self.at += 1;
            if self.digits() == 0 {
                self.at = whole;
            }
        }
        let fraction = self.at;
        if matches!(self.next(), Some(b'e' | b'E')) {
            self.at += 1;
            if matches!(self.next(), Some(b'+' | b'-')) {
                self.at += 1;
            }
            if self.digits() == 0 {
                self.at = fraction;
            }
        }
        let text = self.text.get(start..self.at)?;
        if self.at > whole {
            return text.parse().ok().map(Json::Float);
        }
        Some(
            text.parse()
                .map_or_else(|_| Json::Big(text.to_owned()), Json::Int),
        )
    }

    /// The string after its opening quote, "" when it is not kept.
    fn string(&mut self, keep: bool) -> Result<String, Error> {
        let begin = self.at - 1;
        let mut out = String::new();
        loop {
            let start = self.at;
            while self
                .next()
                .is_some_and(|b| b != b'"' && b != b'\\' && b >= b' ')
            {
                self.at += 1;
            }
            if keep {
                out.push_str(self.text.get(start..self.at).unwrap_or_default());
            }
            match self.next() {
                None => return self.error("Unterminated string starting at", begin),
                Some(b'"') => {
                    self.at += 1;
                    return Ok(out);
                }
                Some(b'\\') => {
                    self.at += 1;
                    let c = self.escape(begin)?;
                    if keep {
                        out.push(c);
                    }
                }
                Some(_) => return self.error("Invalid control character at", self.at),
            }
        }
    }

    /// The character an escape stands for, the reader on the one after the backslash.
    fn escape(&mut self, begin: usize) -> Result<char, Error> {
        let at = self.at;
        let c = match self.next() {
            None => return self.error("Unterminated string starting at", begin),
            Some(b'u') => return self.unicode_escape(),
            Some(c @ (b'"' | b'\\' | b'/')) => char::from(c),
            Some(b'b') => '\x08',
            Some(b'f') => '\x0c',
            Some(b'n') => '\n',
            Some(b'r') => '\r',
            Some(b't') => '\t',
            Some(_) => return self.error("Invalid \\escape", at - 1),
        };
        self.at += 1;
        Ok(c)
    }

    /// Four hexadecimal digits with something of the text after them.
    fn hex4(&self, at: usize) -> Option<u32> {
        let digits = self
            .text
            .get(at..at + 4)
            .filter(|_| at + 4 < self.bytes.len())?;
        digits
            .bytes()
            .all(|b| b.is_ascii_hexdigit())
            .then(|| u32::from_str_radix(digits, 16).ok())
            .flatten()
    }

    fn unicode_escape(&mut self) -> Result<char, Error> {
        const WRONG: &str = "Invalid \\uXXXX escape";
        let Some(first) = self.hex4(self.at + 1) else {
            return self.error(WRONG, self.at);
        };
        self.at += 5;
        if !(0xd800..0xe000).contains(&first) {
            return Ok(char::from_u32(first).unwrap_or('?'));
        }
        let paired =
            self.bytes.get(self.at..self.at + 2) == Some(b"\\u") && self.at + 6 < self.bytes.len();
        if first < 0xdc00 && paired {
            let Some(second) = self.hex4(self.at + 2) else {
                return self.error(WRONG, self.at + 1);
            };
            if (0xdc00..0xe000).contains(&second) {
                self.at += 6;
                return Ok(
                    char::from_u32(0x1_0000 + ((first - 0xd800) << 10) + (second - 0xdc00))
                        .unwrap_or('?'),
                );
            }
        }
        // Half a character. Python keeps it, and prints it as "?"; a Rust string cannot hold it.
        Ok('?')
    }

    /// The list of these names, one for all the records that have it: records of one reply have
    /// the same fields.
    fn one_list(&mut self, names: Vec<Arc<str>>) -> LeftOut {
        if let Some(known) = self.left_out.iter().find(|known| ***known == *names) {
            return Arc::clone(known);
        }
        let list = LeftOut::from(names);
        self.left_out.push(Arc::clone(&list));
        list
    }

    /// A key after its opening quote.
    fn key(&mut self) -> Result<Arc<str>, Error> {
        let start = self.at;
        let plain = |b: &u8| *b != b'"' && *b != b'\\' && *b >= b' ';
        let length = self
            .bytes
            .get(start..)
            .unwrap_or_default()
            .iter()
            .take_while(|b| plain(b))
            .count();
        let end = start + length;
        if self.bytes.get(end) != Some(&b'"') {
            // One with an escape in it, or a mistake.
            return self.string(true).map(Arc::from);
        }
        self.at = end + 1;
        let text = self.text;
        let key = text.get(start..end).unwrap_or_default();
        Ok(Arc::clone(
            self.keys.entry(key).or_insert_with(|| Arc::from(key)),
        ))
    }

    fn object(&mut self, keep: Keep<'_>) -> Result<Json, Error> {
        let mut map = Map::new();
        let mut left_out: Vec<Arc<str>> = Vec::new();
        self.skip_space();
        match self.next() {
            Some(b'}') => {
                self.at += 1;
                return Ok(Json::Map(map));
            }
            Some(b'"') => {}
            _ => return self.error(QUOTED_NAME, self.at),
        }
        loop {
            self.at += 1;
            let key = self.key()?;
            self.skip_space();
            if self.next() != Some(b':') {
                return self.error("Expecting ':' delimiter", self.at);
            }
            self.at += 1;
            self.skip_space();
            let wanted = keep.of_key(&key);
            let value = self.value(wanted)?;
            if !matches!(wanted, Keep::Nothing) {
                map.insert(key, value);
            } else if matches!(keep, Keep::Record(_)) {
                left_out.push(key);
            }
            self.skip_space();
            match self.next() {
                Some(b'}') => {
                    self.at += 1;
                    map.shrink();
                    if !left_out.is_empty() {
                        map.leave_out(self.one_list(left_out));
                    }
                    return Ok(Json::Map(map));
                }
                Some(b',') => self.at += 1,
                _ => return self.error("Expecting ',' delimiter", self.at),
            }
            self.skip_space();
            if self.next() != Some(b'"') {
                return self.error(QUOTED_NAME, self.at);
            }
        }
    }

    fn list(&mut self, keep: Keep<'_>) -> Result<Json, Error> {
        let mut items = Vec::new();
        self.skip_space();
        if self.next() == Some(b']') {
            self.at += 1;
            return Ok(Json::List(items));
        }
        loop {
            let value = self.value(keep.of_item())?;
            if !matches!(keep, Keep::Nothing) {
                items.push(value);
            }
            self.skip_space();
            match self.next() {
                Some(b']') => {
                    self.at += 1;
                    return Ok(Json::List(items));
                }
                Some(b',') => self.at += 1,
                _ => return self.error("Expecting ',' delimiter", self.at),
            }
            self.skip_space();
        }
    }
}

/// How a value is written (`json.dumps`).
#[derive(Debug, Clone, Copy, Default)]
pub struct Style {
    /// Spaces a level, each item on its own line; None writes one line.
    pub indent: Option<usize>,
    /// Characters past ASCII as they are (`ensure_ascii=False`).
    pub unicode: bool,
    pub sort_keys: bool,
}

/// The value as `json.dumps` writes it.
pub fn dumps(value: &Json, style: Style) -> String {
    let mut out = String::new();
    write_value(&mut out, value, style, 0);
    out
}

fn write_value(out: &mut String, value: &Json, style: Style, level: usize) {
    match value {
        Json::Null => out.push_str("null"),
        Json::Bool(true) => out.push_str("true"),
        Json::Bool(false) => out.push_str("false"),
        Json::Int(n) => out.push_str(&n.to_string()),
        Json::Big(digits) => out.push_str(digits),
        Json::Float(f) if f.is_nan() => out.push_str("NaN"),
        Json::Float(f) if f.is_infinite() => {
            out.push_str(if *f > 0.0 { "Infinity" } else { "-Infinity" });
        }
        Json::Float(f) => out.push_str(&number::float_repr(*f)),
        Json::Str(text) => write_string(out, text, style.unicode),
        Json::List(items) => {
            write_items(out, ['[', ']'], items.iter(), style, level, |out, item| {
                write_value(out, item, style, level + 1);
            });
        }
        Json::Map(map) => {
            let mut entries: Vec<_> = map.iter().collect();
            if style.sort_keys {
                entries.sort_by_key(|&(key, _)| key);
            }
            write_items(
                out,
                ['{', '}'],
                entries.into_iter(),
                style,
                level,
                |out, (key, item)| {
                    write_string(out, key, style.unicode);
                    out.push_str(": ");
                    write_value(out, item, style, level + 1);
                },
            );
        }
    }
}

fn write_items<T>(
    out: &mut String,
    [open, close]: [char; 2],
    items: impl ExactSizeIterator<Item = T>,
    style: Style,
    level: usize,
    mut write: impl FnMut(&mut String, T),
) {
    out.push(open);
    let empty = items.len() == 0;
    let line = |out: &mut String, level: usize| {
        if let Some(indent) = style.indent {
            out.push('\n');
            out.extend(std::iter::repeat_n(' ', indent * level));
        }
    };
    for (i, item) in items.enumerate() {
        if i > 0 {
            out.push_str(if style.indent.is_some() { "," } else { ", " });
        }
        line(out, level + 1);
        write(out, item);
    }
    if !empty {
        line(out, level);
    }
    out.push(close);
}

fn write_string(out: &mut String, text: &str, unicode: bool) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x0c' => out.push_str("\\f"),
            '\x08' => out.push_str("\\b"),
            c if c >= ' ' && (c <= '~' || unicode) => out.push(c),
            c => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    let written = write!(out, "\\u{unit:04x}");
                    debug_assert!(written.is_ok(), "writing to a String cannot fail");
                }
            }
        }
    }
    out.push('"');
}

static NULL: Json = Json::Null;

impl Json {
    /// The value at a key: null where the key is absent, or where this is no object.
    pub fn get(&self, key: &str) -> &Json {
        self.find(key).unwrap_or(&NULL)
    }

    /// The value at a key, None where the key is absent: what tells a missing field from a null.
    pub fn find(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Map(map) => map.get(key),
            _ => None,
        }
    }

    /// The value at the end of a path of keys, null where any is absent.
    pub fn dig(&self, path: &[&str]) -> &Json {
        path.iter().fold(self, |value, key| value.get(key))
    }

    /// The string, or "" for anything else (`value or ""`).
    pub fn text(&self) -> &str {
        self.as_str().unwrap_or_default()
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Json::Str(text) => Some(text),
            _ => None,
        }
    }

    pub fn as_int(&self) -> Option<i64> {
        match self {
            Json::Int(n) => Some(*n),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Json::Bool(b) => Some(*b),
            _ => None,
        }
    }

    /// An integer or a float as a float.
    pub fn as_float(&self) -> Option<f64> {
        match self {
            Json::Int(n) => Some(number::float(*n)),
            Json::Float(f) => Some(*f),
            _ => None,
        }
    }

    pub fn as_map(&self) -> Option<&Map> {
        match self {
            Json::Map(map) => Some(map),
            _ => None,
        }
    }

    /// The items of a list, none for anything else (`value or []`).
    pub fn items(&self) -> &[Json] {
        match self {
            Json::List(items) => items,
            _ => &[],
        }
    }

    /// Whether Python takes the value for true.
    pub fn truthy(&self) -> bool {
        match self {
            Json::Null => false,
            Json::Bool(b) => *b,
            Json::Int(n) => *n != 0,
            Json::Big(_) => true,
            Json::Float(f) => *f != 0.0,
            Json::Str(text) => !text.is_empty(),
            Json::List(items) => !items.is_empty(),
            Json::Map(map) => !map.is_empty(),
        }
    }

    /// `repr(value)`, as an error message shows it.
    pub fn repr(&self) -> String {
        match self {
            Json::Null => "None".to_owned(),
            Json::Bool(true) => "True".to_owned(),
            Json::Bool(false) => "False".to_owned(),
            Json::Int(n) => n.to_string(),
            Json::Big(digits) => digits.clone(),
            Json::Float(f) => number::float_repr(*f),
            Json::Str(text) => crate::text::repr(text),
            Json::List(items) => format!(
                "[{}]",
                items.iter().map(Json::repr).collect::<Vec<_>>().join(", ")
            ),
            Json::Map(map) => {
                let pairs: Vec<_> = map
                    .iter()
                    .map(|(k, v)| format!("{}: {}", crate::text::repr(k), v.repr()))
                    .collect();
                format!("{{{}}}", pairs.join(", "))
            }
        }
    }

    /// The value with every string in it made safe to print ([`crate::text::printable`]); the
    /// keys stay as they are.
    #[must_use]
    pub fn printable(mut self) -> Json {
        self.make_printable();
        self
    }

    fn make_printable(&mut self) {
        match self {
            Json::Str(text) if !text.chars().all(crate::chars::is_printable) => {
                *text = crate::text::printable(text);
            }
            Json::List(items) => items.iter_mut().for_each(Json::make_printable),
            Json::Map(map) => map.values_mut().for_each(Json::make_printable),
            _ => {}
        }
    }
}

/// An object of the pairs, in their order.
pub fn object<const N: usize>(pairs: [(&str, Json); N]) -> Json {
    Json::Map(pairs.into_iter().collect())
}

impl From<bool> for Json {
    fn from(value: bool) -> Self {
        Json::Bool(value)
    }
}

impl From<i64> for Json {
    fn from(value: i64) -> Self {
        Json::Int(value)
    }
}

impl From<f64> for Json {
    fn from(value: f64) -> Self {
        Json::Float(value)
    }
}

impl From<&str> for Json {
    fn from(value: &str) -> Self {
        Json::Str(value.to_owned())
    }
}

impl From<String> for Json {
    fn from(value: String) -> Self {
        Json::Str(value)
    }
}

impl<T: Into<Json>> From<Vec<T>> for Json {
    fn from(value: Vec<T>) -> Self {
        Json::List(value.into_iter().map(Into::into).collect())
    }
}

impl<T: Into<Json>> From<Option<T>> for Json {
    fn from(value: Option<T>) -> Self {
        value.map_or(Json::Null, Into::into)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_fields_asked_for_are_kept_and_the_rest_still_checked() {
        let records = Records {
            list: "jobs",
            fields: &["id"],
        };
        let reply = r#"{"meta": {"a": 1}, "jobs": [{"id": 1, "other": {"deep": [1, 2]}}]}"#;
        let found = parse_records(reply, records).unwrap();
        assert_eq!(
            dumps(&found, Style::default()),
            r#"{"meta": {"a": 1}, "jobs": [{"id": 1}]}"#
        );
        let broken = parse_records(r#"{"jobs": [{"other": [1,]}]}"#, records).unwrap_err();
        assert_eq!(
            broken.to_string(),
            "Expecting value: line 1 column 24 (char 23)"
        );
    }
}
