//! Dates read by a format, as `time.strptime` reads them.

use ct_text::chars::{decimal, is_space};
use jiff::civil::DateTime;
use jiff::tz::TimeZone;

/// A text that is no date of a format.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub(crate) enum Error {
    #[error(
        "time data {} does not match format {}",
        ct_text::text::repr(text),
        ct_text::text::repr(format)
    )]
    Unlike { text: String, format: String },
    #[error("unconverted data remains: {0}")]
    Rest(String),
    #[error("day is out of range for month")]
    NoSuchDay,
    #[error("year {0} is out of range")]
    NoSuchYear(i16),
    #[error("second must be in 0..59")]
    NoSuchSecond,
}

/// The figures read so far, by the letter of the directive.
#[derive(Debug, Clone, Copy, Default)]
struct Read {
    year: i16,
    month: i8,
    day: i8,
    hour: i8,
    minute: i8,
    second: i8,
}

impl Read {
    fn with(mut self, directive: char, value: i16) -> Self {
        // Every other directive has two digits at most.
        let small = i8::try_from(value).unwrap_or(0);
        match directive {
            'Y' => self.year = value,
            'm' => self.month = small,
            'd' => self.day = small,
            'H' => self.hour = small,
            'M' => self.minute = small,
            _ => self.second = small,
        }
        self
    }
}

/// The date and clock of a text. The format has %Y, %m, %d, %H, %M, %S, white space (which
/// stands for any run of it) and plain characters.
pub(crate) fn parse(text: &str, format: &str) -> Result<DateTime, Error> {
    let found = matched(text, format, Read::default());
    let (read, rest) = found.ok_or_else(|| Error::Unlike {
        text: text.to_owned(),
        format: format.to_owned(),
    })?;
    if !rest.is_empty() {
        return Err(Error::Rest(rest.to_owned()));
    }
    if read.year == 0 {
        return Err(Error::NoSuchYear(0));
    }
    let date = jiff::civil::Date::new(read.year, read.month, read.day)
        .map_err(|_out_of_range| Error::NoSuchDay)?;
    let time = jiff::civil::Time::new(read.hour, read.minute, read.second, 0)
        .map_err(|_out_of_range| Error::NoSuchSecond)?;
    Ok(date.to_datetime(time))
}

/// The Unix time of a date and clock of UTC.
pub(crate) fn universal(at: DateTime) -> i64 {
    at.duration_since(DateTime::constant(1970, 1, 1, 0, 0, 0, 0))
        .as_secs()
}

/// The Unix time of a local date and clock: of two (a clock set back) the first, and one that
/// was passed over by the offset before it. None for the last days of the year 9999.
pub(crate) fn local(at: DateTime) -> Option<i64> {
    let found = TimeZone::system().to_ambiguous_timestamp(at).compatible();
    found.ok().map(jiff::Timestamp::as_second)
}

/// The figures of the first way the whole format fits the start of the text, and what is left
/// of it. A directive takes two digits where it can, and one where the rest fits only so.
fn matched<'t>(text: &'t str, format: &str, read: Read) -> Option<(Read, &'t str)> {
    let mut letters = format.chars();
    let Some(first) = letters.next() else {
        return Some((read, text));
    };
    if first == '%' {
        let directive = letters.next()?;
        return lengths(directive)
            .iter()
            .filter_map(|&length| figure(text, directive, length))
            .find_map(|(value, rest)| {
                matched(rest, letters.as_str(), read.with(directive, value))
            });
    }
    if is_space(first) {
        let least = text.trim_start_matches(is_space);
        let runs = text.char_indices().take_while(|&(_, c)| is_space(c));
        let mut ends: Vec<usize> = runs.map(|(at, c)| at + c.len_utf8()).collect();
        debug_assert!(
            ends.last()
                .is_none_or(|&end| text.get(end..) == Some(least))
        );
        ends.reverse();
        return ends
            .into_iter()
            .find_map(|end| matched(text.get(end..)?, letters.as_str(), read));
    }
    // A letter fits in either case: strptime's patterns are compiled so.
    let mut rest = text.chars();
    let fits = rest.next()?.eq_ignore_ascii_case(&first);
    fits.then(|| matched(rest.as_str(), letters.as_str(), read))?
}

fn lengths(directive: char) -> &'static [usize] {
    if directive == 'Y' { &[4] } else { &[2, 1] }
}

/// The value of so many digits a directive takes at the start of a text.
fn figure(text: &str, directive: char, length: usize) -> Option<(i16, &str)> {
    let mut rest = text.chars();
    let digits: Vec<char> = rest.by_ref().take(length).collect();
    let mut value = 0_i16;
    for (place, &c) in digits.iter().enumerate() {
        // A day of one digit may have a space before it.
        let blank = directive == 'd' && length == 2 && place == 0 && c == ' ';
        let digit = if blank {
            0
        } else {
            i16::try_from(decimal(c)?).ok()?
        };
        value = value * 10 + digit;
    }
    let low = i16::from(directive == 'd' || directive == 'm');
    let high = match directive {
        'Y' => 9999,
        'm' => 12,
        'd' => 31,
        'H' => 23,
        'M' => 59,
        _ => 61,
    };
    (digits.len() == length && (low..=high).contains(&value)).then_some((value, rest.as_str()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_directive_gives_a_digit_back_where_the_rest_needs_it() {
        let read = |text| parse(text, "%Y%m%d").map(|at| (at.month(), at.day()));
        assert_eq!(read("2026111"), Ok((11, 1)));
        assert_eq!(read("2026131"), Ok((1, 31)));
        assert_eq!(read("20260230"), Err(Error::NoSuchDay));
    }

    #[test]
    fn a_leap_second_is_read_and_refused() {
        assert_eq!(
            parse("2026 1 1 23:59:61", "%Y %m %d %H:%M:%S"),
            Err(Error::NoSuchSecond)
        );
    }
}
