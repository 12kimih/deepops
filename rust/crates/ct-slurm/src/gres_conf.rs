//! gres.conf as Slurm reads it: a node's lines, the device files they name, the type its
//! `AutoDetect` gives a card.

use std::env;
use std::path::{Path, PathBuf};

use ct_text::text::{lines, strip, words};
use indexmap::IndexMap;

use crate::hosts::{expand_ranges, hostnames};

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

/// The device files of a line's File: /dev/nvidia0, /dev/nvidia[0-3,5]. None for a list that is
/// no list.
pub fn files(text: &str) -> Option<Vec<String>> {
    let mut found = Vec::new();
    let mut depth = 0;
    let separate = |c: char| {
        match c {
            '[' => depth += 1,
            ']' => depth -= 1,
            _ => {}
        }
        c == ',' && depth == 0
    };
    for path in text
        .split(separate)
        .map(strip)
        .filter(|path| !path.is_empty())
    {
        let bracketed = path
            .split_once('[')
            .and_then(|(head, rest)| rest.split_once(']').map(|(list, tail)| (head, list, tail)));
        match bracketed.filter(|(_, list, _)| {
            !list.is_empty()
                && list
                    .bytes()
                    .all(|b| b.is_ascii_digit() || b == b',' || b == b'-')
        }) {
            Some((head, list, tail)) => found.extend(
                expand_ranges(list)?
                    .into_iter()
                    .map(|n| format!("{head}{n}{tail}")),
            ),
            None => found.push(path.to_owned()),
        }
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
