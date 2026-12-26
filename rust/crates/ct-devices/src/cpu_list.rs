//! The kernel's lists of CPUs: "0-3,8".

use std::collections::BTreeSet;

use ct_text::text::{partition, strip};

use crate::said::integer;

/// The CPUs of a list; an error in words for one that is none.
pub(crate) fn parse(text: &str) -> Result<BTreeSet<i64>, String> {
    let mut found = BTreeSet::new();
    for part in strip(text).split(',').filter(|part| !part.is_empty()) {
        let (first, last) = partition(part, "-");
        let first = integer(first)?;
        let last = if last.is_empty() {
            first
        } else {
            integer(last)?
        };
        found.extend(first..=last);
    }
    Ok(found)
}

/// The shortest list of the CPUs, in ranges.
pub(crate) fn shortest(cpus: impl IntoIterator<Item = i64>) -> String {
    let cpus: BTreeSet<i64> = cpus.into_iter().collect();
    let mut runs: Vec<(i64, i64)> = Vec::new();
    for cpu in cpus {
        match runs.last_mut() {
            Some((_, last)) if *last + 1 == cpu => *last = cpu,
            _ => runs.push((cpu, cpu)),
        }
    }
    let written: Vec<String> = runs
        .into_iter()
        .map(|(first, last)| {
            if first == last {
                first.to_string()
            } else {
                format!("{first}-{last}")
            }
        })
        .collect();
    written.join(",")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_list_is_written_in_its_shortest_form() {
        let cpus = parse(" 8,0-2,1,10-9\n").unwrap();
        assert_eq!(shortest(cpus), "0-2,8");
        assert_eq!(shortest([]), "");
        assert!(parse("a-b").is_err());
    }
}
