//! Calendar days as the reports count them.

use ct_sys::time;
use jiff::civil::Date;

/// The day before; the first there is, for that.
pub fn before(day: Date) -> Date {
    day.yesterday().unwrap_or(day)
}

/// The day after; the last there is, for that.
pub fn after(day: Date) -> Date {
    day.tomorrow().unwrap_or(day)
}

/// The days from one to another, both among them; none where the last is before the first.
pub fn span(first: Date, last: Date) -> impl Iterator<Item = Date> {
    first
        .series(jiff::Span::new().days(1))
        .take_while(move |day| *day <= last)
}

/// Days in a text, those in a row as one: "2026-12-10 ~ 2026-12-15, 2026-12-20".
pub fn listed(days: &[Date]) -> String {
    let mut rows: Vec<(Date, Date)> = Vec::new();
    for day in days {
        match rows.last_mut() {
            Some((_, last)) if after(*last) == *day => *last = *day,
            _ => rows.push((*day, *day)),
        }
    }
    let text = |(first, last): &(Date, Date)| {
        if first == last {
            first.to_string()
        } else {
            format!("{first} ~ {last}")
        }
    };
    rows.iter().map(text).collect::<Vec<_>>().join(", ")
}

/// Today, by the host's own clock.
pub fn today() -> Date {
    time::local(time::seconds_now()).date()
}

/// A "2026-12-25" and nothing else (`date.fromisoformat` of Python 3.9).
pub fn parse(text: &str) -> Option<Date> {
    let shaped = text.len() == 10
        && text.bytes().enumerate().all(|(i, byte)| match i {
            4 | 7 => byte == b'-',
            _ => byte.is_ascii_digit(),
        });
    let number = |from: usize, to: usize| text.get(from..to)?.parse::<i16>().ok();
    if !shaped {
        return None;
    }
    let (month, day) = (number(5, 7)?, number(8, 10)?);
    let year = number(0, 4).filter(|year| *year > 0)?;
    Date::new(year, i8::try_from(month).ok()?, i8::try_from(day).ok()?).ok()
}
