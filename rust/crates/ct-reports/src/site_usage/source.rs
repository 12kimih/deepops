//! The sources of a site, as its config lists them.

use std::collections::BTreeSet;

use ct_site::Site;
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;
use ct_text::text::strip;
use indexmap::IndexMap;

/// A Prometheus the site reads.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Source {
    pub name: String,
    pub url: String,
    /// What it asks for at its door, or "".
    pub token: String,
    /// Label matchers that take this site's share of another cluster, or "" for the site's own.
    pub matching: String,
    /// This site's names of its `QoS`.
    pub qos: IndexMap<String, String>,
}

/// The sources that are the site's own clusters: their GPUs and disks are the site's.
pub fn own(sources: &[Source]) -> impl Iterator<Item = &Source> {
    sources.iter().filter(|source| source.matching.is_empty())
}

/// Reads one label matcher (`account=~"t1|t2"`) and what is left after it.
fn matcher(text: &str) -> Option<&str> {
    let text = text.trim_start();
    let word = |c: char| c.is_alphanumeric() || c == '_';
    if !text.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_') {
        return None;
    }
    let text = text.trim_start_matches(word).trim_start();
    let text = ["!=", "=~", "!~", "="]
        .iter()
        .find_map(|sign| text.strip_prefix(sign))?;
    let mut rest = text.trim_start().strip_prefix('"')?.char_indices();
    let text = rest.as_str();
    loop {
        match rest.next()? {
            // Not at a line's end, which no escape reaches over.
            (_, '\\') => drop(rest.next().filter(|(_, c)| *c != '\n')?),
            (at, '"') => return text.get(at + 1..),
            _ => {}
        }
    }
}

/// Whether a text is label matchers as an expression has them between its braces, or empty.
fn is_match(text: &str) -> bool {
    let mut left = text.trim_start();
    while !left.is_empty() {
        let Some(rest) = matcher(left).map(str::trim_start) else {
            return false;
        };
        left = match rest.strip_prefix(',') {
            Some(rest) => rest.trim_start(),
            None if rest.is_empty() => rest,
            None => return false,
        };
    }
    true
}

fn source(at: usize, given: &Json) -> Result<Source, String> {
    let (Some(name), Some(url)) = (given.get("name").as_str(), given.get("url").as_str()) else {
        return Err(format!("sources[{at}] needs a name and a url"));
    };
    let place = format!("sources[{at}] ({name})");
    let fits = |key: &str, value: &Json| match key {
        // Every mount is shown now: accepted while configs written before may have it.
        "mounts" => true,
        "name" | "url" | "token" | "match" => matches!(value, Json::Str(_)),
        "qos" => matches!(value, Json::Map(_)),
        _ => false,
    };
    let keys = given.as_map().into_iter().flat_map(Map::iter);
    let bad: BTreeSet<String> = keys
        .filter(|(key, value)| !fits(key, value))
        .map(|(key, _)| key.to_string())
        .collect();
    if !bad.is_empty() {
        let bad: Vec<String> = bad.into_iter().collect();
        let bad = bad.join(", ");
        return Err(format!(
            "{place}: {bad}: not name, url, token, match, qos of their types"
        ));
    }
    let matching = given.get("match").text();
    if !is_match(matching) {
        return Err(format!(
            "{place}: match is label matchers, account=~\"t1.*\""
        ));
    }
    let mut qos = IndexMap::new();
    for (theirs, ours) in given.get("qos").as_map().into_iter().flat_map(Map::iter) {
        let ours = ours
            .as_str()
            .ok_or_else(|| format!("{place}: qos maps a QoS to this site's name"))?;
        qos.insert(theirs.to_string(), ours.to_owned());
    }
    Ok(Source {
        name: name.to_owned(),
        url: url.to_owned(),
        token: given.get("token").text().to_owned(),
        matching: strip(matching).to_owned(),
        qos,
    })
}

/// The sources of a config, checked; `path` is the config's, for what is said of a wrong one.
pub fn load(entries: &[Json], path: &str) -> Result<Vec<Source>, Failure> {
    let wrong = |why: String| Failure::CannotRun(format!("{path}: {why}"));
    let read = entries
        .iter()
        .enumerate()
        .map(|(at, given)| source(at, given));
    let mut sources: Vec<Source> = read.collect::<Result<_, _>>().map_err(wrong)?;
    let names: BTreeSet<&str> = sources.iter().map(|source| source.name.as_str()).collect();
    if names.len() != sources.len() {
        return Err(wrong("sources: each name once".to_owned()));
    }
    let site = Site::load();
    sources.sort_by_cached_key(|source| site.host_key(&source.name));
    Ok(sources)
}
