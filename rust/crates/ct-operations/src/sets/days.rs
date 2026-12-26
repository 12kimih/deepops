//! The names of dated sets, and which of them go.

use ct_sys::time;
use ct_text::chars::decimal;
use jiff::ToSpan as _;
use jiff::civil::DateTime;

/// Whether a name is a date's: 2026-12-26.
pub(crate) fn is_day(name: &str) -> bool {
    let mut chars = name.chars();
    let shaped = "0000-00-00".chars().all(|shape| {
        chars.next().is_some_and(|c| {
            if shape == '0' {
                decimal(c).is_some()
            } else {
                c == shape
            }
        })
    });
    shaped && chars.next().is_none()
}

/// Whether a name is that of a set not yet complete: .2026-12-26.partial.
pub(crate) fn is_partial(name: &str) -> bool {
    name.strip_prefix('.')
        .and_then(|name| name.strip_suffix(".partial"))
        .is_some_and(is_day)
}

/// The dates of the names, the oldest first.
pub(crate) fn dated<S: AsRef<str>>(names: &[S]) -> Vec<&str> {
    let mut days: Vec<&str> = names
        .iter()
        .map(AsRef::as_ref)
        .filter(|name| is_day(name))
        .collect();
    days.sort_unstable();
    days
}

/// The names to delete from a daily or weekly directory: dated sets beyond the newest so many,
/// the oldest first, then partial sets an interrupted run left behind.
pub(crate) fn to_remove<S: AsRef<str>>(names: &[S], keep: i64) -> Vec<&str> {
    let mut gone = dated(names);
    let keep = usize::try_from(keep).unwrap_or(0);
    gone.truncate(gone.len().saturating_sub(keep));
    let mut partial: Vec<&str> = names
        .iter()
        .map(AsRef::as_ref)
        .filter(|name| is_partial(name))
        .collect();
    partial.sort_unstable();
    gone.extend(partial);
    gone
}

/// The last weekday (1 Monday to 7) up to a moment: the day the week's set is due from.
pub(crate) fn weekly_since(now: DateTime, weekday: i64) -> String {
    let ago = (i64::from(now.weekday().to_monday_one_offset()) - weekday).rem_euclid(7);
    time::day(now.checked_sub(ago.days()).unwrap_or(now))
}

#[cfg(test)]
mod tests {
    use jiff::civil::date;

    use super::*;

    #[test]
    fn the_newest_stay_and_what_an_interrupted_run_left_goes() {
        let names = [
            "2026-11-01",
            "2026-11-03",
            ".2026-11-01.partial",
            "2026-11-02",
            "notes",
            "2026-10-31",
            "2026-11-03x",
        ];
        assert_eq!(
            to_remove(&names, 2),
            ["2026-10-31", "2026-11-01", ".2026-11-01.partial"]
        );
        assert_eq!(to_remove(&names, 10), [".2026-11-01.partial"]);
    }

    #[test]
    fn a_week_is_due_from_the_last_such_day() {
        let wednesday = date(2026, 11, 25).at(3, 0, 0, 0);
        assert_eq!(
            [3, 7, 1, 4].map(|day| weekly_since(wednesday, day)),
            ["2026-11-25", "2026-11-22", "2026-11-23", "2026-11-19"]
        );
    }
}
