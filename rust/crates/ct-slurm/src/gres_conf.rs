//! gres.conf as Slurm reads it: a node's lines, the device files they name, the type its
//! `AutoDetect` gives a card.

use std::env;
use std::path::{Path, PathBuf};

use ct_text::number::parse_int;
use ct_text::text::{lines, strip, words};
use indexmap::IndexMap;

use crate::hosts::hostnames;

/// The directory slurmd keeps the files a configless node fetched in.
const FETCHED: &str = "/run/slurm/conf";

/// The gres.conf beside the slurm.conf Slurm's own commands read here: the file `$SLURM_CONF`
/// names, else the built-in directory's, else the copy of a configless node.
pub fn path(slurm_dir: &Path) -> PathBuf {
    if let Some(named) = env::var_os("SLURM_CONF").filter(|named| !named.is_empty()) {
        return Path::new(&named).with_file_name("gres.conf");
    }
    let found = [slurm_dir, Path::new(FETCHED)]
        .into_iter()
        .find(|directory| directory.join("slurm.conf").exists());
    found.unwrap_or(slurm_dir).join("gres.conf")
}

/// A line: its keys as they are written.
pub type Line = IndexMap<String, String>;

/// A node's lines and the `AutoDetect` that applies to it, "off" where none is set. A line
/// without `NodeName` is every node's; `AutoDetect` alone on a line too, and a node's own
/// replaces it.
pub fn node_lines(text: &str, node: &str) -> (Vec<Line>, String) {
    let mut found = Vec::new();
    let mut common = "off".to_owned();
    let mut own = None;
    for raw in lines(text) {
        let raw = strip(raw.split('#').next().unwrap_or_default());
        let fields: Line = words(raw)
            .into_iter()
            .filter_map(|word| word.split_once('='))
            .map(|(k, v)| (k.to_owned(), v.to_owned()))
            .collect();
        let keys: IndexMap<String, &String> = fields
            .iter()
            .map(|(key, value)| (key.to_lowercase(), value))
            .collect();
        let nodes = keys.get("nodename");
        if raw.is_empty()
            || nodes.is_some_and(|nodes| !hostnames(nodes).iter().any(|name| name == node))
        {
            continue;
        }
        if let Some(detect) = keys.get("autodetect") {
            if nodes.is_some() {
                own = Some(detect.to_lowercase());
            } else if keys.len() == 1 {
                common = detect.to_lowercase();
                continue;
            }
        }
        if keys.contains_key("name") {
            found.push(fields);
        }
    }
    (found, own.unwrap_or(common))
}

/// The numbers of a list such as 0-3,8 (a part without its last is one, an empty part none); None
/// for one that is no list.
fn numbers(list: &str) -> Option<Vec<i64>> {
    let mut found = Vec::new();
    for part in list.split(',').filter(|part| !part.is_empty()) {
        let (first, last) = part.split_once('-').unwrap_or((part, ""));
        let last = if last.is_empty() { first } else { last };
        found.extend(parse_int(first)?..=parse_int(last)?);
    }
    Some(found)
}

/// A path around its first list of numbers: /dev/nvidia[0-3] is (/dev/nvidia, 0-3, "").
fn listed(path: &str) -> Option<(&str, &str, &str)> {
    let is_list = |c: char| c.is_ascii_digit() || c == ',' || c == '-';
    path.match_indices('[').find_map(|(at, _)| {
        let (head, rest) = path.split_at_checked(at)?;
        let (list, tail) = rest.strip_prefix('[')?.split_once(']')?;
        let is_one = !list.is_empty() && list.chars().all(is_list);
        (is_one && !head.contains('\n') && !tail.contains('\n')).then_some((head, list, tail))
    })
}

/// The device files of a line's File: /dev/nvidia0, /dev/nvidia[0-3,5]. None for a list that is
/// no list.
pub fn files(text: &str) -> Option<Vec<String>> {
    let mut found = Vec::new();
    let mut rest = text;
    while !rest.is_empty() {
        // A comma parts two paths unless it stands in a bracket: the next one after it closes.
        let parts = |(at, _): &(usize, &str)| {
            let after = rest.get(at + 1..).unwrap_or_default();
            let next = after.find(['[', ']']).and_then(|next| after.get(next..));
            !next.is_some_and(|next| next.starts_with(']'))
        };
        let end = rest.match_indices(',').find(parts).map(|(at, _)| at);
        let (path, left) = match end {
            Some(at) => (rest.get(..at), rest.get(at + 1..)),
            None => (Some(rest), None),
        };
        let path = strip(path.unwrap_or_default());
        match listed(path) {
            Some((head, list, tail)) => {
                let numbers = numbers(list)?;
                found.extend(numbers.iter().map(|n| format!("{head}{n}{tail}")));
            }
            None if path.is_empty() => {}
            None => found.push(path.to_owned()),
        }
        rest = left.unwrap_or_default();
    }
    Some(found)
}

/// A card's name as Slurm's `AutoDetect` compares it: NVML's, lower case, spaces as underscores.
pub fn nvml_name(name: &str) -> String {
    strip(name).to_lowercase().replace(' ', "_")
}

/// The one of the types Slurm's `AutoDetect` gives a card of a name: the longest that is part of
/// it, "" where none is: Slurm ignores such a card.
pub fn autodetect_type<'t>(name: &str, types: &[&'t str]) -> &'t str {
    let found = nvml_name(name);
    let within = types
        .iter()
        .copied()
        .filter(|kind| !kind.is_empty() && found.contains(&kind.to_lowercase()));
    // Of equals the first, as Python's max has it.
    within
        .rev()
        .max_by_key(|kind| kind.chars().count())
        .unwrap_or_default()
}
