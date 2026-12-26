//! Slurm's host lists: gpu[1,3-5],rack[1-2]-n[01-02].

use std::collections::{BTreeMap, BTreeSet};

use ct_text::number::parse_int;
use ct_text::text::all_digits;

/// A range "3" or "3-5" of digits alone, as written.
fn range(part: &str) -> Option<(&str, &str)> {
    let (first, last) = part.split_once('-').unwrap_or((part, part));
    (all_digits(first) && all_digits(last)).then_some((first, last))
}

/// A number in so many digits at least. Not by the width of `format!`, which ends the program past
/// 65,535.
fn padded(number: i64, digits: usize) -> String {
    let plain = number.to_string();
    let zeros = "0".repeat(digits.saturating_sub(plain.len()));
    zeros + &plain
}

/// 0-2,5 as [0, 1, 2, 5]; None for anything else.
pub fn expand_ranges(spec: &str) -> Option<Vec<i64>> {
    let mut out = Vec::new();
    for part in spec.split(',') {
        let (first, last) = range(part)?;
        out.extend(parse_int(first)?..=parse_int(last)?);
    }
    Some(out)
}

fn expand(token: &str, names: &mut Vec<String>) {
    let bracketed = token
        .split_once('[')
        .and_then(|(head, rest)| rest.split_once(']').map(|(spec, tail)| (head, spec, tail)));
    let Some((prefix, spec, suffix)) = bracketed else {
        if !token.is_empty() {
            names.push(token.to_owned());
        }
        return;
    };
    for part in spec.split(',').filter(|part| !part.is_empty()) {
        // One of numbers past 64 bits is no range: it stays a name, and is seen.
        let numbers = range(part)
            .filter(|_| part.contains('-'))
            .and_then(|(low, high)| {
                Some((low.chars().count(), parse_int(low)?..=parse_int(high)?))
            });
        match numbers {
            Some((digits, numbers)) => {
                for i in numbers {
                    expand(&format!("{prefix}{}{suffix}", padded(i, digits)), names);
                }
            }
            None => expand(&format!("{prefix}{part}{suffix}"), names),
        }
    }
}

/// The names of a host list, zero padding kept. In this process: a call of `scontrol show
/// hostnames` a job would take most of the time of anything that walks the job list.
pub fn hostnames(list: &str) -> Vec<String> {
    let mut names = Vec::new();
    if list == "(null)" || list.starts_with("None") {
        return names;
    }
    let mut token = String::new();
    let mut depth = 0;
    for c in list.chars() {
        match c {
            '[' => depth += 1,
            ']' => depth -= 1,
            ',' if depth == 0 => {
                expand(&std::mem::take(&mut token), &mut names);
                continue;
            }
            _ => {}
        }
        token.push(c);
    }
    expand(&token, &mut names);
    names
}

/// A name around its last number: gpu01-ib is (gpu, 01, -ib).
fn numbered(name: &str) -> Option<(&str, &str, &str)> {
    let end = name.rfind(|c| ct_text::chars::decimal(c).is_some())?;
    let end = end + name.get(end..)?.chars().next()?.len_utf8();
    let (head, suffix) = name.split_at(end);
    let start = head.rfind(|c| ct_text::chars::decimal(c).is_none());
    let start = start.map_or(0, |at| {
        at + head
            .get(at..)
            .and_then(|rest| rest.chars().next())
            .map_or(0, char::len_utf8)
    });
    let (prefix, digits) = head.split_at(start);
    Some((prefix, digits, suffix))
}

/// Names as one short host list, the inverse of [`hostnames`]: gpu[1-3,5],master. Names that
/// differ only in their last number share a bracket, zero padding kept, one for each width of it:
/// n01 beside n002 is another host than n1. Sorted by a key, a bracket by its first host, each
/// name once.
pub fn hostlist<K: Ord>(names: &[String], key: impl Fn(&str) -> K) -> String {
    let mut out: Vec<(K, String)> = Vec::new();
    let mut families: BTreeMap<(&str, &str), BTreeSet<&str>> = BTreeMap::new();
    for name in names.iter().collect::<BTreeSet<_>>() {
        // A number past 64 bits is in no range; its host is listed as it is.
        match numbered(name).filter(|(_, digits, _)| parse_int(digits).is_some()) {
            Some((prefix, digits, suffix)) => {
                families.entry((prefix, suffix)).or_default().insert(digits);
            }
            None => out.push((key(name), name.clone())),
        }
    }
    for ((prefix, suffix), digits) in families {
        // Each padded width, and the numbers that fill it, in a bracket of its own.
        let is_padded = |digits: &&&str| digits.starts_with('0') && digits.len() > 1;
        let widths: BTreeSet<usize> = digits.iter().filter(is_padded).map(|d| d.len()).collect();
        let mut brackets: BTreeMap<usize, BTreeSet<i64>> = BTreeMap::new();
        for d in digits {
            let width = widths.get(&d.len()).copied().unwrap_or(0);
            brackets.entry(width).or_default().extend(parse_int(d));
        }
        for (digits, numbers) in brackets {
            let mut ranges: Vec<(i64, i64)> = Vec::new();
            for &n in &numbers {
                match ranges.last_mut() {
                    Some((_, last)) if *last + 1 == n => *last = n,
                    _ => ranges.push((n, n)),
                }
            }
            let Some(first) = numbers.first() else {
                continue;
            };
            let first = format!("{prefix}{}{suffix}", padded(*first, digits));
            let shown = if numbers.len() == 1 {
                first.clone()
            } else {
                let spec: Vec<String> = ranges
                    .iter()
                    .map(|&(a, b)| {
                        if b > a {
                            format!("{}-{}", padded(a, digits), padded(b, digits))
                        } else {
                            padded(a, digits)
                        }
                    })
                    .collect();
                format!("{prefix}[{}]{suffix}", spec.join(","))
            };
            out.push((key(&first), shown));
        }
    }
    out.sort();
    out.into_iter()
        .map(|(_, shown)| shown)
        .collect::<Vec<_>>()
        .join(",")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn short(names: &[&str]) -> String {
        let names: Vec<String> = names.iter().map(|&name| name.to_owned()).collect();
        hostlist(&names, str::to_owned)
    }

    #[test]
    fn a_host_whose_number_is_past_64_bits_is_not_lost() {
        let past = "a99999999999999999999";
        assert_eq!(short(&[past, "a1", "a2"]), "a[1-2],a99999999999999999999");
        assert_eq!(hostnames(past), [past]);
        // A range of them is no range: it is seen as it was written.
        assert_eq!(
            hostnames("a[99999999999999999998-99999999999999999999]"),
            ["a99999999999999999998-99999999999999999999"]
        );
    }

    #[test]
    fn a_number_of_any_width_is_written() {
        let zeros = "0".repeat(70_000);
        let (one, two) = (format!("a{zeros}1"), format!("a{zeros}2"));
        let list = short(&[&one, &two]);
        assert_eq!(list, format!("a[{zeros}1-{zeros}2]"));
        assert_eq!(hostnames(&list), [one, two]);
    }
}
