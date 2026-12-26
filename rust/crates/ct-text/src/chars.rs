//! What a character is to Python: its width in a terminal, whether it prints, whether it is space.

use std::cmp::Ordering;

use crate::unicode::{COMBINING, DECIMAL, UNPRINTABLE, WIDE, WORD};

fn within(table: &[(u32, u32)], c: char) -> Option<u32> {
    let n = u32::from(c);
    let found = table.binary_search_by(|&(low, high)| {
        if high < n {
            Ordering::Less
        } else if low > n {
            Ordering::Greater
        } else {
            Ordering::Equal
        }
    });
    found
        .ok()
        .and_then(|i| table.get(i))
        .map(|&(low, _)| n - low)
}

/// Terminal columns the character takes: two for a wide one, none for a combining mark.
pub fn columns(c: char) -> usize {
    if c.is_ascii() {
        1
    } else if within(&COMBINING, c).is_some() {
        0
    } else if within(&WIDE, c).is_some() {
        2
    } else {
        1
    }
}

/// `str.isprintable` of one character.
pub fn is_printable(c: char) -> bool {
    if c.is_ascii() {
        !c.is_ascii_control()
    } else {
        within(&UNPRINTABLE, c).is_none()
    }
}

/// `str.isspace` of one character: what `split()` and `strip()` cut at too.
pub fn is_space(c: char) -> bool {
    matches!(
        c,
        '\t'..='\r' | '\x1c'..=' ' | '\u{85}' | '\u{a0}' | '\u{1680}' | '\u{2000}'..='\u{200a}'
            | '\u{2028}' | '\u{2029}' | '\u{202f}' | '\u{205f}' | '\u{3000}'
    )
}

/// Whether the character is one of a word (`\w`): a letter or a number of any script, or `_`.
pub fn is_word(c: char) -> bool {
    if c.is_ascii() {
        c.is_ascii_alphanumeric() || c == '_'
    } else {
        within(&WORD, c).is_some()
    }
}

/// The value of a decimal digit of any script, as `\d` and `int()` take it.
pub fn decimal(c: char) -> Option<u32> {
    if c.is_ascii() {
        c.to_digit(10)
    } else {
        within(&DECIMAL, c).map(|offset| offset % 10)
    }
}
