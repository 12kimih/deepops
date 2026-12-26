//! The times of a window: written as a minute of this host's local time, counted in seconds.

use ct_sys::time;
use ct_text::i18n::Language;
use ct_text::number;
use jiff::civil::DateTime;
use jiff::tz::TimeZone;

/// A time in seconds since 1970.
#[derive(Debug, Clone, Copy, PartialEq, PartialOrd)]
pub(super) struct Moment(pub(super) f64);

const SHAPE: &[u8; 16] = b"0000-00-00T00:00";

fn parsed(minute: &str) -> Option<DateTime> {
    let shaped = minute.len() == SHAPE.len()
        && minute.bytes().zip(SHAPE).all(|(c, shape)| {
            if *shape == b'0' {
                c.is_ascii_digit()
            } else {
                c == *shape
            }
        });
    shaped.then(|| minute.parse().ok()).flatten()
}

/// Whether a text is a minute as a window states it (2026-12-09T02:00), of a day there is.
pub(super) fn is_minute(minute: &str) -> bool {
    parsed(minute).is_some()
}

impl Moment {
    /// The moment of a minute; the start of time for what is none.
    pub(super) fn of(minute: &str) -> Self {
        let at = parsed(minute).and_then(|at| TimeZone::system().to_timestamp(at).ok());
        Moment(at.map_or(0.0, |at| number::float(at.as_second())))
    }

    pub(super) fn now() -> Self {
        Moment(time::now())
    }

    pub(super) fn plus(self, seconds: f64) -> Self {
        Moment(self.0 + seconds)
    }

    fn local(self) -> DateTime {
        time::local(number::truncate(self.0))
    }

    /// The minute it is in, as a window states it.
    pub(super) fn minute(self) -> String {
        time::iso_second(self.local())
            .chars()
            .take(SHAPE.len())
            .collect()
    }

    /// "2026-12-09 02:00": as the administrators read it.
    pub(super) fn plain(self) -> String {
        time::minute(self.local())
    }

    /// "2026-12-09(Wed) 02:00": as people plan by it.
    pub(super) fn day(self, language: Language) -> String {
        time::weekday_minute(self.local(), language)
    }

    /// The same beside another: the clock alone on that one's day.
    pub(super) fn day_beside(self, other: Moment, language: Language) -> String {
        time::moment(
            self.local(),
            other.local(),
            time::OtherDay::Weekday(language),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_minute_is_of_a_day_there_is() {
        assert!(is_minute("2026-12-09T02:00"));
        for wrong in [
            "",
            "2026-02-30T09:00",
            "2026-12-09T24:00",
            "2026-12-09T02:00:00",
            "2026-12-09 02:00",
            "2026-12-09T02:00\n",
            "+026-12-09T02:00",
        ] {
            assert!(!is_minute(wrong), "{wrong}");
        }
    }

    #[test]
    fn a_minute_is_the_same_there_and_back() {
        let minute = "2026-12-09T02:00";
        assert_eq!(Moment::of(minute).plus(59.0).minute(), minute);
    }
}
