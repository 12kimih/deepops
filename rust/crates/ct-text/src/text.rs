//! Strings as Python cuts, matches, quotes and sorts them.

use std::fmt::Write as _;
use std::str::Utf8Error;

use crate::chars::{decimal, is_printable, is_space};

/// Bytes that are no UTF-8; its text says where, in Python's words.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub struct NotUtf8(String);

/// The text of a file's bytes as `Path.read_text` gives it: every line end a newline.
pub fn of_file(bytes: Vec<u8>) -> Result<String, NotUtf8> {
    let text = String::from_utf8(bytes)
        .map_err(|error| NotUtf8(why_not_utf8(error.as_bytes(), error.utf8_error())))?;
    Ok(if text.contains('\r') {
        text.replace("\r\n", "\n").replace('\r', "\n")
    } else {
        text
    })
}

fn why_not_utf8(bytes: &[u8], error: Utf8Error) -> String {
    let start = error.valid_up_to();
    let wrong = bytes.get(start).copied().unwrap_or_default();
    let (end, why) = match error.error_len() {
        None => (bytes.len(), "unexpected end of data"),
        Some(length) if (0xc2..0xf5).contains(&wrong) => {
            (start + length, "invalid continuation byte")
        }
        Some(length) => (start + length, "invalid start byte"),
    };
    let place = if end == start + 1 {
        format!("byte 0x{wrong:02x} in position {start}")
    } else {
        format!("bytes in position {start}-{}", end.saturating_sub(1))
    };
    format!("'utf-8' codec can't decode {place}: {why}")
}

/// `text.strip()`.
pub fn strip(text: &str) -> &str {
    text.trim_matches(is_space)
}

/// `text.rstrip()`.
pub fn rstrip(text: &str) -> &str {
    text.trim_end_matches(is_space)
}

/// `text.lstrip()`.
pub fn lstrip(text: &str) -> &str {
    text.trim_start_matches(is_space)
}

/// `text.split()`: at runs of white space, no empty words.
pub fn words(text: &str) -> Vec<&str> {
    text.split(is_space)
        .filter(|word| !word.is_empty())
        .collect()
}

/// `text.splitlines()`: at every line boundary Python knows, not only a newline.
pub fn lines(text: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut rest = text;
    while !rest.is_empty() {
        let boundary = |c: char| {
            matches!(
                c,
                '\n' | '\r'
                    | '\x0b'
                    | '\x0c'
                    | '\x1c'
                    | '\x1d'
                    | '\x1e'
                    | '\u{85}'
                    | '\u{2028}'
                    | '\u{2029}'
            )
        };
        let Some((at, end)) = rest.char_indices().find(|&(_, c)| boundary(c)) else {
            found.push(rest);
            break;
        };
        let (line, tail) = rest.split_at(at);
        found.push(line);
        rest = tail
            .strip_prefix("\r\n")
            .or_else(|| tail.strip_prefix(end))
            .unwrap_or_default();
    }
    found
}

/// The comma-separated parts of a list, the empty ones left out.
pub fn listed(text: &str) -> Vec<&str> {
    text.split(',').filter(|part| !part.is_empty()).collect()
}

/// `text.partition(separator)`: all of it and nothing where the separator is not in it.
pub fn partition<'a>(text: &'a str, separator: &str) -> (&'a str, &'a str) {
    text.split_once(separator).unwrap_or((text, ""))
}

/// Whether the text is not empty and all of it digits (`re.fullmatch(r"\d+", text)`).
pub fn all_digits(text: &str) -> bool {
    !text.is_empty() && text.chars().all(|c| decimal(c).is_some())
}

/// Bytes in hexadecimal, lower case, as `bytes.hex()` writes them.
pub fn hex(bytes: &[u8]) -> String {
    bytes
        .iter()
        .flat_map(|byte| [byte >> 4, byte & 0xf])
        .filter_map(|half| char::from_digit(half.into(), 16))
        .collect()
}

/// `repr(text)`.
pub fn repr(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for c in text.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => out.extend(['\\', c]),
            c if is_printable(c) => out.push(c),
            c => {
                let n = u32::from(c);
                let written = match n {
                    0..=0xff => write!(out, "\\x{n:02x}"),
                    0x100..=0xffff => write!(out, "\\u{n:04x}"),
                    _ => write!(out, "\\U{n:08x}"),
                };
                debug_assert!(written.is_ok(), "writing to a String cannot fail");
            }
        }
    }
    out.push(quote);
    out
}

/// The text safe to print: a control character becomes "?" and other white space a space.
///
/// Job names, comments and reasons are anyone's free text, and JSON carries an escape sequence
/// in them whole: a job named ESC]0;... would retitle the terminal of whoever lists it.
pub fn printable(text: &str) -> String {
    let safe = |c| {
        if is_printable(c) {
            c
        } else if is_space(c) {
            ' '
        } else {
            '?'
        }
    };
    text.chars().map(safe).collect()
}

/// `fnmatch.fnmatchcase(name, pattern)`: `*`, `?`, `[seq]` and `[!seq]`.
pub fn glob_matches(name: &str, pattern: &str) -> bool {
    let name: Vec<char> = name.chars().collect();
    let pattern: Vec<char> = pattern.chars().collect();
    let (mut n, mut p) = (0, 0);
    // Where to go on from when the text after the last star did not match.
    let mut star: Option<(usize, usize)> = None;
    loop {
        let step = match pattern.get(p) {
            Some('*') => {
                star = Some((p, n));
                p += 1;
                continue;
            }
            Some(_) => name.get(n).and_then(|&c| one_matches(c, &pattern, p)),
            None if n == name.len() => return true,
            None => None,
        };
        if let Some(next) = step {
            n += 1;
            p = next;
            continue;
        }
        let Some((star_at, taken)) = star else {
            return false;
        };
        if taken >= name.len() {
            return false;
        }
        star = Some((star_at, taken + 1));
        n = taken + 1;
        p = star_at + 1;
    }
}

/// The place after the pattern's element at `p`, if that element takes `c`.
fn one_matches(c: char, pattern: &[char], p: usize) -> Option<usize> {
    let first = *pattern.get(p)?;
    if first == '?' {
        return Some(p + 1);
    }
    if first != '[' {
        return (c == first).then_some(p + 1);
    }
    // A bracket closes at the first ] that is not its first member; without one it is a plain [.
    let mut start = p + 1;
    let negated = pattern.get(start) == Some(&'!');
    if negated {
        start += 1;
    }
    let search_from = if pattern.get(start) == Some(&']') {
        start + 1
    } else {
        start
    };
    let Some(length) = pattern
        .get(search_from..)
        .and_then(|rest| rest.iter().position(|&c| c == ']'))
    else {
        return (c == '[').then_some(p + 1);
    };
    let end = search_from + length;
    let set = pattern.get(start..end).unwrap_or_default();
    (set_holds(set, c) != negated).then_some(end + 1)
}

fn set_holds(set: &[char], c: char) -> bool {
    let mut rest = set;
    loop {
        rest = match rest {
            [low, '-', high, tail @ ..] => {
                if (*low..=*high).contains(&c) {
                    return true;
                }
                tail
            }
            [one, tail @ ..] => {
                if *one == c {
                    return true;
                }
                tail
            }
            [] => return false,
        };
    }
}

/// A part of a name in natural order: numbers as numbers, before words.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub enum Part {
    /// A run of digits: how many are left without leading zeros, then the digits, so that a
    /// number of any length compares by its value.
    Number(usize, String),
    Word(String),
}

/// A sort key that reads the numbers in a name as numbers: gpu2 before gpu10.
pub fn natural(name: &str) -> Vec<Part> {
    let mut parts = Vec::new();
    let mut rest = name;
    while let Some(first) = rest.chars().next() {
        let digits = decimal(first).is_some();
        let end = rest
            .find(|c| decimal(c).is_some() != digits)
            .unwrap_or(rest.len());
        let (part, tail) = rest.split_at(end);
        parts.push(if digits {
            let value: String = part
                .chars()
                .filter_map(|c| decimal(c).and_then(|d| char::from_digit(d, 10)))
                .collect();
            let value = value.trim_start_matches('0');
            Part::Number(value.len(), value.to_owned())
        } else {
            Part::Word(part.to_owned())
        });
        rest = tail;
    }
    parts
}

/// Why `shlex.split` refused a line.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum SplitError {
    #[error("No closing quotation")]
    Quotation,
    #[error("No escaped character")]
    Escape,
}

/// `shlex.split(text)`: words as a POSIX shell quotes them.
pub fn shell_words(text: &str) -> Result<Vec<String>, SplitError> {
    let mut found = Vec::new();
    let mut word: Option<String> = None;
    let mut chars = text.chars();
    while let Some(c) = chars.next() {
        match c {
            ' ' | '\t' | '\r' | '\n' => found.extend(word.take()),
            '\\' => word
                .get_or_insert_default()
                .push(chars.next().ok_or(SplitError::Escape)?),
            '\'' => {
                let into = word.get_or_insert_default();
                loop {
                    match chars.next().ok_or(SplitError::Quotation)? {
                        '\'' => break,
                        c => into.push(c),
                    }
                }
            }
            '"' => {
                let into = word.get_or_insert_default();
                loop {
                    match chars.next().ok_or(SplitError::Quotation)? {
                        '"' => break,
                        '\\' => match chars.next().ok_or(SplitError::Escape)? {
                            c @ ('"' | '\\') => into.push(c),
                            c => into.extend(['\\', c]),
                        },
                        c => into.push(c),
                    }
                }
            }
            c => word.get_or_insert_default().push(c),
        }
    }
    found.extend(word);
    Ok(found)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_star_goes_back_for_more() {
        assert!(glob_matches("QOSMaxGRESPerJob", "*PerJob*"));
        assert!(glob_matches("aab", "*ab"));
        assert!(!glob_matches("gpu10", "gpu?"));
        assert!(glob_matches("a]b", "a[]x]b"));
        assert!(glob_matches("[a", "[a"));
    }

    #[test]
    fn a_byte_is_two_digits() {
        assert_eq!(hex(&[0, 0xa, 0xf0, 0xff]), "000af0ff");
    }

    #[test]
    fn numbers_in_names_sort_as_numbers() {
        let mut names = ["gpu10", "gpu2", "gpu", "a30-2", "a4-1"];
        names.sort_by_key(|n| natural(n));
        assert_eq!(names, ["a4-1", "a30-2", "gpu", "gpu2", "gpu10"]);
    }
}
