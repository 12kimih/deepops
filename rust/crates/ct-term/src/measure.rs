//! Widths in terminal columns, and texts cut, wrapped and worded to them.

use std::borrow::Cow;

use ct_text::chars::{columns, decimal, is_space};
use ct_text::i18n::{Language, say};
use ct_text::number::{self, general, grouped};
use ct_text::text::{lstrip, rstrip, strip};

/// Terminal columns the text takes: wide characters count two, combining marks none.
pub fn width(text: &str) -> usize {
    if text.is_ascii() {
        text.len()
    } else {
        text.chars().map(columns).sum()
    }
}

/// The text cut to so many columns (0: whole), its last one a mark when anything was cut.
pub fn truncated(text: &str, limit: usize) -> Cow<'_, str> {
    if limit == 0 || width(text) <= limit {
        return Cow::Borrowed(text);
    }
    let mut out = String::new();
    let mut used = 0;
    for c in text.chars() {
        if used + columns(c) + 1 > limit {
            break;
        }
        out.push(c);
        used += columns(c);
    }
    out.push('~');
    Cow::Owned(out)
}

/// The length in bytes of the link at the start of the text, a space after it included.
///
/// A link is one word, never broken: across lines it is two strings, neither of which opens.
fn link(text: &str) -> Option<usize> {
    let scheme =
        text.find(|c: char| !(c.is_ascii_lowercase() || c.is_ascii_digit() || "+.-".contains(c)))?;
    let (name, rest) = text.split_at_checked(scheme)?;
    if !name.starts_with(|c: char| c.is_ascii_lowercase()) {
        return None;
    }
    let address = rest.strip_prefix("://")?;
    let end = address.find(is_space).unwrap_or(address.len());
    let space = usize::from(address.get(end..).is_some_and(|tail| tail.starts_with(' ')));
    (end > 0).then_some(scheme + "://".len() + end + space)
}

/// Whether the comma at a byte groups a number's digits (4,096): such a one ends no line.
fn groups_digits(text: &str, comma: usize) -> bool {
    let digit = |c: Option<char>| c.is_some_and(|c| decimal(c).is_some());
    let before = text.get(..comma).and_then(|head| head.chars().next_back());
    let mut after = text.get(comma + 1..).unwrap_or_default().chars();
    digit(before)
        && digit(after.next())
        && digit(after.next())
        && digit(after.next())
        && !digit(after.next())
}

/// Whether the slash there follows a name of a path (/home/): not its root, nor within I/O.
fn ends_name(text: &str, at: usize) -> bool {
    let before = text.get(..at).unwrap_or_default().chars().rev().take(2);
    before.filter(|c| !matches!(c, ' ' | ',' | '/')).count() == 2
}

/// The pieces a line may be broken between: after a space, a comma or a name of a path; a link
/// whole.
fn pieces(text: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut at = 0;
    while let Some(rest) = text.get(at..).filter(|rest| !rest.is_empty()) {
        let breaks = |&(i, c): &(usize, char)| match c {
            ' ' => true,
            ',' => !groups_digits(text, at + i),
            '/' => ends_name(text, at + i),
            _ => false,
        };
        let length = link(rest).unwrap_or_else(|| {
            rest.char_indices()
                .find(breaks)
                .map_or(rest.len(), |(i, _)| i + 1)
        });
        found.extend(rest.get(..length));
        at += length;
    }
    found
}

/// The text as lines of at most so many columns, broken after a space, a comma (not one within
/// a number) or the slash after a name of a path; a longer word is cut where the line ends, but a link stays whole.
pub fn wrap(text: &str, limit: usize) -> Vec<String> {
    let mut lines = Vec::new();
    let mut line = String::new();
    for piece in pieces(text) {
        if width(&line) + width(rstrip(piece)) > limit && !strip(&line).is_empty() {
            lines.push(rstrip(&line).to_owned());
            line.clear();
        }
        if !line.is_empty() || !strip(piece).is_empty() {
            line.push_str(piece);
        }
        while width(rstrip(&line)) > limit && link(&line) != Some(line.len()) {
            let mut used = 0;
            let past = line.char_indices().find(|&(i, c)| {
                used += columns(c);
                i > 0 && used > limit // one character wider than a line has one to itself
            });
            let end = past.map_or(line.len(), |(i, _)| i);
            let rest = line.split_off(end);
            lines.push(std::mem::replace(&mut line, rest));
        }
    }
    if !strip(&line).is_empty() || lines.is_empty() {
        lines.push(rstrip(&line).to_owned());
    }
    lines
}

/// The width of the longest piece no line is broken within.
pub fn longest_word(text: &str) -> usize {
    let words = pieces(text).into_iter().map(|piece| width(rstrip(piece)));
    words.max().unwrap_or(0)
}

/// The text wrapped, then at the narrowest width that takes no more lines and cuts no more words,
/// so no word is left alone on the last.
pub fn balanced(text: &str, limit: usize) -> Vec<String> {
    let mut lines = wrap(text, limit);
    let mut limit = limit;
    let least = longest_word(text).max(1);
    while limit > least {
        let narrower = wrap(text, limit - 1);
        if narrower.len() != lines.len() {
            break;
        }
        lines = narrower;
        limit -= 1;
    }
    lines
}

/// How many characters of space a text begins with, and the text after them.
pub(crate) fn indented(text: &str) -> (usize, &str) {
    let body = lstrip(text);
    (text.chars().count() - body.chars().count(), body)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Clock {
    /// squeue's, for elapsed times: M:SS, H:MM:SS, D-HH:MM:SS.
    Short,
    /// As limits are written: [D-]HH:MM:SS.
    Full,
}

/// Seconds as Slurm writes a duration.
pub fn duration(seconds: i64, clock: Clock) -> String {
    let (days, rest) = (seconds.div_euclid(86400), seconds.rem_euclid(86400));
    let (hours, rest) = (rest.div_euclid(3600), rest.rem_euclid(3600));
    let (minutes, seconds) = (rest.div_euclid(60), rest.rem_euclid(60));
    if days != 0 {
        format!("{days}-{hours:02}:{minutes:02}:{seconds:02}")
    } else if clock == Clock::Full {
        format!("{hours:02}:{minutes:02}:{seconds:02}")
    } else if hours != 0 {
        format!("{hours}:{minutes:02}:{seconds:02}")
    } else {
        format!("{minutes}:{seconds:02}")
    }
}

/// A duration in words, never like a clock: "45분", "5시간 12분", "3일 2시간".
pub fn span(seconds: i64, language: Language) -> String {
    let minutes = seconds.div_euclid(60);
    let (days, rest) = (minutes.div_euclid(1440), minutes.rem_euclid(1440));
    let (hours, minutes) = (rest.div_euclid(60), rest.rem_euclid(60));
    let message = match (days, hours, minutes) {
        (0, 0, _) => "{mins}분",
        (0, _, 0) => "{hours}시간",
        (0, _, _) => "{hours}시간 {mins}분",
        (_, 0, _) => "{days:,}일",
        (_, _, _) => "{days:,}일 {hours}시간",
    };
    say(language, message)
        .replace("{days:,}", &grouped(days))
        .replace("{hours}", &hours.to_string())
        .replace("{mins}", &minutes.to_string())
}

/// Bytes in the units quotas and `df -h` use (powers of 1024), to three figures: 1.5K, 20G.
pub fn size(bytes: f64) -> String {
    let mut n = bytes;
    let mut unit = "P";
    for smaller in ["B", "K", "M", "G", "T"] {
        if n.abs() < 1024.0 {
            unit = smaller;
            break;
        }
        n /= 1024.0;
    }
    if unit == "B" {
        return if n == 0.0 {
            "0".to_owned()
        } else {
            format!("{n:.0}B")
        };
    }
    let text = general(n, 3);
    if text.contains('e') {
        format!("{n:.0}{unit}")
    } else {
        format!("{text}{unit}")
    }
}

/// A count as Korean writes it: a round figure in 억 and 만, any other with commas; English
/// with commas alone.
pub fn count(n: f64, unit: &str, language: Language) -> String {
    let n = number::round(n);
    if language == Language::English {
        return grouped(n);
    }
    if n < 10_000 || n.rem_euclid(10_000) != 0 {
        return format!("{}{unit}", grouped(n));
    }
    let round = n.div_euclid(10_000);
    let figures = [
        (round.div_euclid(10_000), "억"),
        (round.rem_euclid(10_000), "만"),
    ];
    let shown = figures
        .iter()
        .filter(|(figure, _)| *figure != 0)
        .map(|(figure, word)| format!("{}{word}", grouped(*figure)));
    shown.chain([unit.to_owned()]).collect::<Vec<_>>().join(" ")
}

/// So many files, as every message says them: 파일 5,000만 개.
pub fn files(n: f64, language: Language) -> String {
    say(language, "파일 {count}").replace("{count}", &count(n, "개", language))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_character_wider_than_the_line_has_one_to_itself() {
        assert_eq!(wrap("가나", 1), ["가", "나"]);
        assert_eq!(balanced("가나", 2), ["가", "나"]);
    }

    #[test]
    fn a_number_and_a_link_are_never_broken() {
        assert_eq!(
            wrap("used 4,096 of 8,192", 8),
            ["used", "4,096 of", "8,192"]
        );
        assert_eq!(
            wrap("see https://example.org/a/b now", 10),
            ["see", "https://example.org/a/b", "now"]
        );
    }

    #[test]
    fn korean_text_takes_two_columns_a_character() {
        assert_eq!((width("스토리지"), width("e\u{301}")), (8, 1));
        assert_eq!(truncated("스토리지", 5), "스토~");
    }
}
