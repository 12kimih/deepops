//! What a limit comes to at a time: the hard limits the kernel gets, and the warn levels.

use ct_slurm::sizes::{KIB, form};
use ct_text::chars::decimal;
use ct_text::text::strip;
use ct_text::{Json, number};
use indexmap::IndexMap;

use super::config::{Config, Limit, People};
use crate::fault::Error;

/// KiB in a TiB.
const TIB: i128 = 1 << 30;
/// The figures a derived number of files is rounded to, so that people can read it.
const FIGURES: u32 = 2;

/// The levels of a limit: blocks in KiB, 0 for none.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Levels {
    pub(super) block_warn: i64,
    pub(super) block_hard: i64,
    pub(super) file_warn: i64,
    pub(super) file_hard: i64,
}

/// `str(value)` of a config's figure.
fn text(value: &Json) -> String {
    value.as_str().map_or_else(|| value.repr(), str::to_owned)
}

/// A size in KiB, as setquota and repquota count blocks.
fn kib(size: &Json) -> Result<i64, Error> {
    let said = text(size);
    // No limit is written as 0, never as a word for none.
    let none = matches!(
        strip(&said).to_lowercase().as_str(),
        "" | "infinity" | "none" | "unlimited"
    );
    let bytes = form("quota")
        .filter(|_| !none && !matches!(size, Json::Bool(_)))
        .and_then(|form| form.parse(&said).ok());
    bytes.map(|bytes| bytes.div_euclid(KIB)).ok_or_else(|| {
        Error::Refused(format!(
            "{} is not a size (a number of KiB, or with K, M, G or T)",
            size.repr()
        ))
    })
}

/// A number of files: 500k is 500,000.
fn inodes(count: &Json) -> Result<i64, Error> {
    let said = text(count);
    let trimmed = strip(&said);
    let digits = trimmed.trim_end_matches(|c: char| decimal(c).is_none());
    let unit = trimmed.get(digits.len()..).map(strip);
    let factor = match unit {
        Some("") => Some(1),
        Some("k") => Some(1_000),
        Some("m") => Some(1_000_000),
        Some("g") => Some(1_000_000_000),
        Some("t") => Some(1_000_000_000_000),
        _ => None,
    };
    let number = Some(digits)
        .filter(|digits| ct_text::text::all_digits(digits))
        .and_then(number::parse_int);
    number
        .zip(factor)
        .and_then(|(number, factor)| number.checked_mul(factor))
        .ok_or_else(|| {
            Error::Refused(format!(
                "{} is not an inode count (a number, or with k, m, g or t)",
                count.repr()
            ))
        })
}

/// The nearest number of two significant figures; a half goes to the even one.
fn figure(n: i128) -> i128 {
    let digits = n.checked_ilog10().map_or(1, |log| log + 1);
    let unit = 10_i128.pow(digits.saturating_sub(FIGURES));
    let (whole, rest) = (n.div_euclid(unit), n.rem_euclid(unit) * 2);
    let up = rest > unit || (rest == unit && whole.rem_euclid(2) == 1);
    (whole + i128::from(up)) * unit
}

fn narrow(value: i128) -> i64 {
    i64::try_from(value).unwrap_or(i64::MAX)
}

/// The levels of a limit at a time, `name` whose it is. The number of files follows the space
/// where the limit names none. An exception that holds then multiplies both, an increase adds
/// to the space and the files grow with it; the space is rounded up to the file system's block
/// size. Without a time no exception holds.
pub(super) fn levels(
    name: &str,
    limit: &Limit,
    config: &Config,
    now: Option<f64>,
    block_kib: i64,
) -> Result<Levels, Error> {
    if !limit.unknown.is_empty() {
        return Err(Error::Refused(format!(
            "{name}: {}: a limit is block_hard and inode_hard; each warn level is warn_fraction of its hard limit",
            limit.unknown.join(", ")
        )));
    }
    let mut block = limit.block_hard.as_ref().map_or(Ok(0), kib)?;
    let mut files = match &limit.inode_hard {
        Some(count) => inodes(count)?,
        None => narrow(figure(
            (i128::from(block) * i128::from(config.inodes_per_tib)).div_euclid(TIB),
        )),
    };
    let holds = limit.exception.filter(|exception| {
        now.is_some_and(|now| {
            number::float(exception.from) <= now && now < number::float(exception.until)
        })
    });
    let times = |n: i64, factor: f64| number::truncate(number::float(n) * factor);
    if let Some(exception) = holds {
        (block, files) = (
            times(block, exception.factor),
            times(files, exception.factor),
        );
    }
    if let Some(increase) = limit.increase.filter(|_| block != 0) {
        let more = block.saturating_add(increase.bytes.div_euclid(1024));
        files = narrow((i128::from(files) * i128::from(more)).div_euclid(i128::from(block)));
        block = more;
    }
    // The largest figure stays one: none is rounded past it.
    block = block
        .saturating_add(block_kib - 1)
        .div_euclid(block_kib)
        .saturating_mul(block_kib);
    Ok(Levels {
        block_warn: times(block, config.warn_fraction),
        block_hard: block,
        file_warn: times(files, config.warn_fraction),
        file_hard: files,
    })
}

/// Everybody's levels, announced or enforced.
pub(super) fn wanted(
    people: &People,
    config: &Config,
    now: Option<f64>,
    block_kib: i64,
) -> Result<IndexMap<String, Levels>, Error> {
    let of = |(user, limit): (&String, &Limit)| {
        Ok((user.clone(), levels(user, limit, config, now, block_kib)?))
    };
    people.iter().map(of).collect()
}

/// Of the limits those the kernel holds at a time.
pub(super) fn due(people: &People, now: f64) -> People {
    people
        .iter()
        .filter(|(_, limit)| number::float(limit.from) <= now)
        .map(|(user, limit)| (user.clone(), limit.clone()))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_derived_number_of_files_is_one_people_can_read() {
        let said = [0, 7, 99, 995, 1234, 234_375, 105, 115].map(figure);
        assert_eq!(said, [0, 7, 99, 1000, 1200, 230_000, 100, 120]);
    }

    #[test]
    fn a_size_is_kib_or_has_a_unit() {
        let read = |text: &str| kib(&Json::from(text)).ok();
        assert_eq!(read("20G"), Some(20 << 20));
        assert_eq!(kib(&Json::Int(1024)).ok(), Some(1024));
        for bad in ["20GB", "-1", "1.5G", "", "none"] {
            assert_eq!(read(bad), None, "{bad}");
        }
        assert_eq!(inodes(&Json::from(" 500 k ")).ok(), Some(500_000));
        assert_eq!(inodes(&Json::from("1.5k")).ok(), None);
    }
}
