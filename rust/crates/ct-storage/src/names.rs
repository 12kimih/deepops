//! Names of files as text, whatever bytes they hold.
//!
//! A name may be any bytes, and what a cleanup lists it must find again by the same bytes. A
//! byte that is no UTF-8 is carried in a `String` as two characters nobody writes (Unicode's
//! noncharacters, set aside for a program's own use): so paths are joined, sorted and
//! compared as text, and give back the bytes they came from. Python carries such a byte as half
//! a character, U+DCNN: the two sort alike beside every character below U+E000.

use std::ffi::{OsStr, OsString};
use std::os::unix::ffi::{OsStrExt as _, OsStringExt as _};
use std::path::PathBuf;

/// The noncharacters: U+FDD0 to U+FDDF carry the first half of a byte, the 16 after them the
/// second.
const FIRST: u32 = 0xfdd0;
const SECOND: u32 = 0xfde0;
const LAST: u32 = 0xfdef;

fn carry(out: &mut String, byte: u8) {
    let half = |base: u32, half: u8| char::from_u32(base + u32::from(half));
    out.extend(half(FIRST, byte >> 4));
    out.extend(half(SECOND, byte & 15));
}

/// A noncharacter a name itself holds: its bytes are carried, so that it comes back.
fn carry_own(out: &mut String, c: char) {
    for byte in c.encode_utf8(&mut [0; 4]).bytes() {
        carry(out, byte);
    }
}

/// A name as text.
pub(crate) fn text(name: &OsStr) -> String {
    let mut out = String::with_capacity(name.len());
    for chunk in name.as_bytes().utf8_chunks() {
        for c in chunk.valid().chars() {
            if (FIRST..=LAST).contains(&u32::from(c)) {
                carry_own(&mut out, c);
            } else {
                out.push(c);
            }
        }
        for &byte in chunk.invalid() {
            carry(&mut out, byte);
        }
    }
    out
}

/// A text cut into what is text and the bytes that are not.
enum Piece<'a> {
    Text(&'a str),
    Byte(u8),
    /// A noncharacter the name itself holds.
    Own(char),
}

fn pieces(text: &str) -> impl Iterator<Item = Piece<'_>> {
    let mut rest = text;
    std::iter::from_fn(move || {
        if let Some((byte, tail)) = carried(rest) {
            // Three bytes that are a character were never bytes that are none.
            if let Some((second, tail)) = carried(tail)
                && let Some((third, tail)) = carried(tail)
                && let Some(c) = std::str::from_utf8(&[byte, second, third])
                    .ok()
                    .and_then(|text| text.chars().next())
            {
                rest = tail;
                return Some(Piece::Own(c));
            }
            rest = tail;
            return Some(Piece::Byte(byte));
        }
        let end = rest.find(|c| half(c, FIRST).is_some());
        let (plain, tail) = rest.split_at(end.unwrap_or(rest.len()));
        rest = tail;
        (!plain.is_empty()).then_some(Piece::Text(plain))
    })
}

fn half(c: char, base: u32) -> Option<u8> {
    let value = u32::from(c).checked_sub(base)?;
    u8::try_from(value).ok().filter(|&value| value < 16)
}

/// The byte a text begins with, where it begins with one carried.
fn carried(text: &str) -> Option<(u8, &str)> {
    let mut chars = text.chars();
    let first = half(chars.next()?, FIRST)?;
    let second = half(chars.next()?, SECOND)?;
    Some(((first << 4) | second, chars.as_str()))
}

/// The bytes a text carries.
pub(crate) fn bytes(text: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(text.len());
    for piece in pieces(text) {
        match piece {
            Piece::Text(text) => out.extend_from_slice(text.as_bytes()),
            Piece::Byte(byte) => out.push(byte),
            Piece::Own(c) => out.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes()),
        }
    }
    out
}

pub(crate) fn os(text: &str) -> OsString {
    OsString::from_vec(bytes(text))
}

pub(crate) fn path(text: &str) -> PathBuf {
    PathBuf::from(os(text))
}

fn written(text: &str, byte_as: impl Fn(u8) -> String) -> String {
    let mut out = String::with_capacity(text.len());
    for piece in pieces(text) {
        match piece {
            Piece::Text(text) => out.push_str(text),
            Piece::Byte(byte) => out.push_str(&byte_as(byte)),
            Piece::Own(c) => out.push(c),
        }
    }
    out
}

/// The text for a person: a byte that is no text as `\xNN`.
pub(crate) fn shown(text: &str) -> String {
    written(text, |byte| format!("\\x{byte:02x}"))
}

/// A rendered textfile, whose label values have their backslashes doubled.
pub(crate) fn metrics(rendered: &str) -> String {
    written(rendered, |byte| format!("\\\\x{byte:02x}"))
}

/// `repr`, which writes such a byte as the half of a character Python has for it.
pub(crate) fn repr(text: &str) -> String {
    let quoted = ct_text::text::repr(&written(text, |byte| {
        char::from_u32(MARKED + u32::from(byte))
            .into_iter()
            .collect()
    }));
    let mut out = String::with_capacity(quoted.len());
    let mut rest = quoted.as_str();
    while let Some((before, tail)) = rest.split_once(MARKED_REPR) {
        let (digits, after) = tail.split_at(tail.len().min(2));
        out.extend([before, "\\udc", digits]);
        rest = after;
    }
    out + rest
}

/// Characters of a private plane that `repr` escapes, one for each byte.
const MARKED: u32 = 0x0010_dc00;
const MARKED_REPR: &str = "\\U0010dc";

/// A JSON text of ASCII ([`ct_text::json::dumps`]) with each carried byte as Python writes it:
/// `\udcNN`.
pub(crate) fn to_json(dumped: &str) -> String {
    let mut plain = String::with_capacity(dumped.len());
    let mut rest = dumped;
    // The escapes of the two halves back to what they stand for; nothing else has them.
    while let Some((before, tail)) = rest.split_once("\\ufd") {
        plain.push_str(before);
        let digits = tail.get(..2).unwrap_or_default();
        let c = u32::from_str_radix(digits, 16)
            .ok()
            .and_then(|low| char::from_u32(0xfd00 | low))
            .filter(|&c| (FIRST..=LAST).contains(&u32::from(c)));
        if let Some(c) = c {
            plain.push(c);
            rest = tail.get(2..).unwrap_or_default();
        } else {
            plain.push_str("\\ufd");
            rest = tail;
        }
    }
    plain.push_str(rest);
    let mut out = String::with_capacity(plain.len());
    for piece in pieces(&plain) {
        match piece {
            Piece::Text(text) => out.push_str(text),
            Piece::Byte(byte) => out.extend(["\\udc", &format!("{byte:02x}")]),
            Piece::Own(c) => out.extend(["\\u", &format!("{:04x}", u32::from(c))]),
        }
    }
    out
}

/// A JSON text of Python's with each `\udcNN` that is no half of a pair as the byte it carries.
pub(crate) fn from_json(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    // The first half of a pair came just before.
    let mut paired = false;
    while let Some(at) = rest.find('\\') {
        let (before, escape) = rest.split_at(at);
        out.push_str(before);
        paired &= before.is_empty();
        let digits = escape.strip_prefix("\\u").and_then(|tail| tail.get(..4));
        let unit = digits.and_then(|digits| u32::from_str_radix(digits, 16).ok());
        let length = match unit {
            Some(_) => 6,
            // A backslash and what it escapes, a backslash too.
            None => 1 + escape.chars().nth(1).map_or(0, char::len_utf8),
        };
        let (escape, tail) = escape.split_at(length);
        let own = unit
            .filter(|unit| (FIRST..=LAST).contains(unit))
            .and_then(char::from_u32);
        let byte = unit.and_then(|unit| u8::try_from(unit.checked_sub(0xdc00)?).ok());
        if let Some(c) = own {
            carry_own(&mut out, c);
        } else if let Some(byte) = byte.filter(|&byte| byte >= 0x80 && !paired) {
            carry(&mut out, byte);
        } else {
            out.push_str(escape);
        }
        paired = !paired && unit.is_some_and(|unit| (0xd800..0xdc00).contains(&unit));
        rest = tail;
    }
    out + rest
}

/// How many characters Python counts in the text: one for each byte that is none.
pub(crate) fn length(text: &str) -> usize {
    pieces(text)
        .map(|piece| match piece {
            Piece::Text(text) => text.chars().count(),
            Piece::Byte(_) | Piece::Own(_) => 1,
        })
        .sum()
}

#[cfg(test)]
mod tests {
    use super::*;
    use ct_text::json::{Style, dumps, parse};

    const ODD: &[&[u8]] = &[
        b"plain",
        b"\xff\xfe",
        b"a\xffb\xed\xb3\xbf",
        "학습 \u{fdd8}\u{fdef} \u{1f600}".as_bytes(),
        b"\xe2\x82",
        b"back\\slash \\udcff \"q\"\n",
        b"",
    ];

    #[test]
    fn a_name_comes_back_byte_for_byte() {
        for &name in ODD {
            let carried = text(OsStr::from_bytes(name));
            assert_eq!(bytes(&carried), name);
            let json = to_json(&dumps(&carried.as_str().into(), Style::default()));
            assert!(json.is_ascii());
            assert_eq!(parse(&from_json(&json)).unwrap().text(), carried);
        }
    }

    #[test]
    fn a_byte_that_is_no_text_is_written_as_python_does() {
        let carried = text(OsStr::from_bytes(b"a\xff'"));
        assert_eq!(shown(&carried), "a\\xff'");
        assert_eq!(repr(&carried), "\"a\\udcff'\"");
        assert_eq!(length(&carried), 3);
        assert_eq!(
            to_json(&dumps(&carried.as_str().into(), Style::default())),
            "\"a\\udcff'\""
        );
    }

    #[test]
    fn a_noncharacter_of_a_name_is_a_character() {
        let carried = text("\u{fdd0}a".as_ref());
        assert_eq!((shown(&carried), length(&carried)), ("\u{fdd0}a".into(), 2));
        assert_eq!(repr(&carried), "'\\ufdd0a'");
        let json = to_json(&dumps(&carried.as_str().into(), Style::default()));
        assert_eq!(json, "\"\\ufdd0a\"");
    }

    #[test]
    fn half_a_pair_is_told_from_a_whole_one() {
        let pair = r#""😀 \\udcff 📿 \udcff""#;
        assert_eq!(
            bytes(parse(&from_json(pair)).unwrap().text()),
            ["\u{1f600} \\udcff \u{1f4ff} ".as_bytes(), b"\xff"].concat()
        );
    }
}
