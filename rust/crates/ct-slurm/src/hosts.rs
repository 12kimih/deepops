//! Slurm's host lists: gpu[1,3-5],rack[1-2]-n[01-02].

use std::collections::{BTreeMap, BTreeSet};

use ct_text::number::parse_int;
use ct_text::text::all_digits;

/// A range "3" or "3-5" of digits alone, as written.
fn range(part: &str) -> Option<(&str, &str)> {
    let (first, last) = part.split_once('-').unwrap_or((part, part));
    (all_digits(first) && all_digits(last)).then_some((first, last))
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
        match range(part).filter(|_| part.contains('-')) {
            Some((low, high)) => {
                let digits = low.chars().count();
                for i in parse_int(low).unwrap_or(0)..=parse_int(high).unwrap_or(-1) {
                    expand(&format!("{prefix}{i:0digits$}{suffix}"), names);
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
/// differ only in their last number share a bracket, zero padding kept; sorted by a key, a
/// bracket by its first host, each name once.
pub fn hostlist<K: Ord>(names: &[String], key: impl Fn(&str) -> K) -> String {
    let mut out: Vec<(K, String)> = Vec::new();
    let mut families: BTreeMap<(&str, &str), BTreeSet<&str>> = BTreeMap::new();
    for name in names.iter().collect::<BTreeSet<_>>() {
        match numbered(name) {
            Some((prefix, digits, suffix)) => {
                families.entry((prefix, suffix)).or_default().insert(digits);
            }
            None => out.push((key(name), name.clone())),
        }
    }
    for ((prefix, suffix), digits) in families {
        // The padded width, if any is padded; the numbers that fit it go in its bracket.
        let padded = digits
            .iter()
            .filter(|d| d.starts_with('0') && d.len() > 1)
            .map(|d| d.len())
            .max()
            .unwrap_or(0);
        let mut brackets: BTreeMap<usize, BTreeSet<i64>> = BTreeMap::new();
        for d in digits {
            let digits = if padded > 0 && d.len() == padded {
                padded
            } else {
                0
            };
            brackets.entry(digits).or_default().extend(parse_int(d));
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
            let first = format!("{prefix}{first:0digits$}{suffix}");
            let shown = if numbers.len() == 1 {
                first.clone()
            } else {
                let spec: Vec<String> = ranges
                    .iter()
                    .map(|&(a, b)| {
                        if b > a {
                            format!("{a:0digits$}-{b:0digits$}")
                        } else {
                            format!("{a:0digits$}")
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
