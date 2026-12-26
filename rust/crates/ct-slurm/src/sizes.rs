//! The one reading of an amount of bytes in each form a tool takes.
//!
//! Some tools spell a binary unit as a decimal one: Prometheus reads "128GB" as 128 GiB,
//! rsyslog "1g" as 1 GiB but "1G" as 10^9 bytes, Kubernetes "100G" as 10^11 bytes.

use ct_text::number;
use ct_text::text::{repr, strip};

use crate::tables::{FORMS, NO_SIZE};

pub const KIB: i64 = 1 << 10;
pub const MIB: i64 = 1 << 20;
pub const GIB: i64 = 1 << 30;

/// One tool's way of writing a size.
#[derive(Debug, Clone, Copy)]
pub struct Form {
    pub name: &'static str,
    /// The tool, and the page that says how it reads a size.
    pub reader: &'static str,
    /// The bytes of each unit as written.
    pub units: &'static [(&'static str, i64)],
    /// Units that are decimal multiples: refused where a size is written.
    pub decimal: &'static [(&'static str, i64)],
    /// The bytes of a number without a unit; 0 where a unit is required.
    pub bare: i64,
    /// Units are read without regard to case.
    pub fold: bool,
    /// A share of the whole ("50%") is also taken.
    pub percent: bool,
    pub fractions: bool,
}

/// A value the tool would not read as a size.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum Error {
    #[error("{} is a share, not a size", repr(.0))]
    Share(String),
    #[error("{} is not a size {reader} reads", repr(value))]
    Unreadable { value: String, reader: &'static str },
}

/// The form of a tool.
pub fn form(name: &str) -> Option<&'static Form> {
    FORMS.iter().find(|form| form.name == name)
}

impl Form {
    /// The bytes of a value as the tool reads them, a part of a byte rounded up; 0 for a value
    /// that sets no size.
    pub fn parse(&self, value: &str) -> Result<i64, Error> {
        let text = strip(value);
        if text.ends_with('%') {
            return Err(Error::Share(value.to_owned()));
        }
        if NO_SIZE.contains(&text.to_lowercase().as_str()) {
            return Ok(0);
        }
        let unreadable = || Error::Unreadable {
            value: value.to_owned(),
            reader: self.reader,
        };
        let digit = |c| ct_text::chars::decimal(c).is_some();
        let whole = text.find(|c| !digit(c)).unwrap_or(text.len());
        let fraction = text
            .get(whole..)
            .and_then(|rest| rest.strip_prefix('.'))
            .map_or(0, |rest| {
                let places = rest.find(|c| !digit(c)).unwrap_or(rest.len());
                if places == 0 { 0 } else { places + 1 }
            });
        let (figure, unit) = text.split_at(whole + fraction);
        let unit = ct_text::text::lstrip(unit);
        if whole == 0
            || (fraction > 0 && !self.fractions)
            || !unit.chars().all(|c| c.is_ascii_alphabetic())
        {
            return Err(unreadable());
        }
        let key = if self.fold {
            unit.to_uppercase()
        } else {
            unit.to_owned()
        };
        let of = |table: &[(&str, i64)]| {
            table
                .iter()
                .find(|(name, _)| *name == key)
                .map(|&(_, bytes)| bytes)
        };
        let bytes = match (of(self.decimal), of(self.units)) {
            (Some(bytes), _) => bytes,
            (None, Some(_)) if unit.is_empty() && self.bare != 0 => self.bare,
            (None, Some(bytes)) if !unit.is_empty() => bytes,
            _ => return Err(unreadable()),
        };
        let figure = number::parse_float(&ascii_digits(figure)).ok_or_else(unreadable)?;
        Ok(number::ceil(figure * number::float(bytes)))
    }
}

/// The figure with the digits of any script as ASCII ones, as Python's `float()` takes them.
fn ascii_digits(figure: &str) -> String {
    let plain = |c| {
        ct_text::chars::decimal(c)
            .and_then(|digit| char::from_digit(digit, 10))
            .unwrap_or(c)
    };
    figure.chars().map(plain).collect()
}

/// MiB of a memory TRES: plain MiB, or a number with a unit and perhaps a fraction (1.50T),
/// whole MiB rounded down; 0 for anything unreadable, as an unset one is.
pub fn memory_mib(value: &str) -> i64 {
    form("slurm")
        .and_then(|form| form.parse(value).ok())
        .map_or(0, |bytes| bytes.div_euclid(MIB))
}

/// Whether so many bytes is a power of two or one and a half times one (0 too: no size).
pub fn binary_round(bytes: i64) -> bool {
    if bytes <= 0 {
        return bytes == 0;
    }
    matches!(bytes >> bytes.trailing_zeros(), 1 | 3)
}

/// The bytes in the largest binary unit that holds them whole: 32G.
pub fn text(bytes: i64) -> String {
    let mut shown = bytes.to_string();
    let mut unit = 1_i64;
    for letter in ['K', 'M', 'G', 'T', 'P', 'E'] {
        unit = unit.saturating_mul(1024);
        if bytes == 0 || bytes.rem_euclid(unit) != 0 {
            break;
        }
        shown = format!("{}{letter}", bytes.div_euclid(unit));
    }
    shown
}
