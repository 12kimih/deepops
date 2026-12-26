//! A time in a program's state file.

use ct_text::{Json, number};

/// A time in seconds since 1970, whole or not as it was written.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) enum Stamp {
    Whole(i64),
    Part(f64),
}

impl Stamp {
    pub(crate) const NEVER: Stamp = Stamp::Whole(0);
    /// The end of what has none.
    pub(crate) const ENDLESS: Stamp = Stamp::Part(f64::INFINITY);

    pub(crate) fn read(value: &Json) -> Option<Self> {
        match value {
            Json::Int(n) => Some(Stamp::Whole(*n)),
            Json::Float(f) => Some(Stamp::Part(*f)),
            _ => None,
        }
    }

    pub(crate) fn seconds(self) -> f64 {
        match self {
            Stamp::Whole(n) => number::float(n),
            Stamp::Part(f) => f,
        }
    }

    /// The whole second it is in.
    pub(crate) fn whole(self) -> i64 {
        match self {
            Stamp::Whole(n) => n,
            Stamp::Part(f) => number::truncate(f),
        }
    }

    pub(crate) fn is_never(self) -> bool {
        self.seconds() == 0.0
    }

    /// The later of two, this one where they are the same.
    pub(crate) fn or_later(self, other: Self) -> Self {
        if other.seconds() > self.seconds() {
            other
        } else {
            self
        }
    }

    /// So many seconds later.
    pub(crate) fn plus(self, seconds: i64) -> Self {
        match self {
            Stamp::Whole(n) => Stamp::Whole(n.saturating_add(seconds)),
            Stamp::Part(f) => Stamp::Part(f + number::float(seconds)),
        }
    }

    pub(crate) fn json(self) -> Json {
        match self {
            Stamp::Whole(n) => n.into(),
            Stamp::Part(f) => f.into(),
        }
    }
}
