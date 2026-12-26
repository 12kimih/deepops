//! The spans that are billed.

use std::fmt;

use jiff::civil::Date;

use crate::days;

/// The first and the last day of a period.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Period {
    pub first: Date,
    pub last: Date,
}

/// The same day of the month before; the day is one every month has.
fn month_before(day: Date) -> Date {
    let last = days::before(day.first_of_month());
    last.with().day(day.day()).build().unwrap_or(last)
}

impl Period {
    /// The last period that ended by a day, periods starting on this day of a month.
    pub fn ended_by(today: Date, start_day: i8) -> Self {
        let this_month = today.with().day(start_day).build().unwrap_or(today);
        let current = if today.day() >= start_day {
            this_month
        } else {
            month_before(this_month)
        };
        Period {
            first: month_before(current),
            last: days::before(current),
        }
    }

    #[must_use]
    pub fn before(self) -> Self {
        Period {
            first: month_before(self.first),
            last: days::before(self.first),
        }
    }

    /// Its name in the record of what was sent, and in the files'.
    pub fn key(self) -> String {
        let [first, last] = [self.first, self.last].map(|day| day.strftime("%Y%m%d"));
        format!("{first}_{last}")
    }
}

impl fmt::Display for Period {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} ~ {}", self.first, self.last)
    }
}
