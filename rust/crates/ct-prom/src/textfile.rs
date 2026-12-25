//! The Prometheus text format `node_exporter`'s textfile collector reads.

use std::collections::BTreeMap;
use std::fs::OpenOptions;
use std::io;
use std::path::Path;

use ct_sys::exits::Failure;
use ct_sys::files;
use ct_text::number;

/// A series: its name and its labels in order.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct Series {
    pub name: String,
    pub labels: Vec<(String, String)>,
}

impl Series {
    /// A series whose labels are put in order.
    pub fn new(name: &str, labels: &[(&str, &str)]) -> Self {
        let mut labels: Vec<_> = labels
            .iter()
            .map(|&(key, value)| (key.to_owned(), value.to_owned()))
            .collect();
        labels.sort();
        Series {
            name: name.to_owned(),
            labels,
        }
    }
}

/// A label's value as the format has it: backslash, quote and newline escaped.
pub fn label_value(value: &str) -> String {
    value
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
        .replace('\n', "\\n")
}

/// One line, the labels in the order given.
pub fn line<K: AsRef<str>, V: AsRef<str>>(name: &str, labels: &[(K, V)], value: &str) -> String {
    let inner = labels
        .iter()
        .map(|(key, text)| format!("{}=\"{}\"", key.as_ref(), label_value(text.as_ref())));
    format!("{name}{{{}}} {value}", inner.collect::<Vec<_>>().join(","))
}

/// The lines of the values, sorted, each with its newline.
pub fn render(values: &BTreeMap<Series, String>) -> String {
    values
        .iter()
        .map(|(series, value)| line(&series.name, &series.labels, value) + "\n")
        .collect()
}

/// The values of a text, the inverse of [`render`]; a line that is no series is left out.
pub fn parse(text: &str) -> BTreeMap<Series, String> {
    ct_text::text::lines(text)
        .into_iter()
        .filter_map(parse_line)
        .collect()
}

fn name_length(text: &str, colon: bool) -> usize {
    let first = |c: char| c.is_ascii_alphabetic() || c == '_' || (colon && c == ':');
    if !text.starts_with(first) {
        return 0;
    }
    text.find(|c: char| !(first(c) || c.is_ascii_digit()))
        .unwrap_or(text.len())
}

fn parse_line(line: &str) -> Option<(Series, String)> {
    let (name, rest) = line.split_at(name_length(line, true));
    let (labels, value) = match rest.strip_prefix('{') {
        // The last "} " ends the labels: a value holds neither, a label may.
        Some(rest) => rest.rsplit_once("} ")?,
        None => ("", rest.strip_prefix(' ')?),
    };
    if name.is_empty() || value.is_empty() || value.contains(ct_text::chars::is_space) {
        return None;
    }
    let mut labels = parse_labels(labels);
    labels.sort();
    Some((
        Series {
            name: name.to_owned(),
            labels,
        },
        value.to_owned(),
    ))
}

fn parse_labels(text: &str) -> Vec<(String, String)> {
    let mut found: Vec<(String, String)> = Vec::new();
    let mut rest = text;
    while let Some(start) = rest.find(|c: char| c.is_ascii_alphabetic() || c == '_') {
        rest = rest.get(start..).unwrap_or_default();
        let (key, after) = rest.split_at(name_length(rest, false));
        rest = after;
        let Some((value, tail)) = after.strip_prefix("=\"").and_then(quoted) else {
            continue;
        };
        rest = tail;
        match found.iter_mut().find(|(known, _)| known == key) {
            Some((_, known)) => *known = value,
            None => found.push((key.to_owned(), value)),
        }
    }
    found
}

/// The text up to the closing quote, its escapes undone, and what follows the quote.
fn quoted(text: &str) -> Option<(String, &str)> {
    let mut value = String::new();
    let mut chars = text.char_indices();
    while let Some((at, c)) = chars.next() {
        match c {
            '"' => return Some((value, text.get(at + 1..)?)),
            '\\' => match chars.next()?.1 {
                'n' => value.push('\n'),
                c @ ('\\' | '"') => value.push(c),
                c => value.extend(['\\', c]),
            },
            c => value.push(c),
        }
    }
    None
}

/// What a producer changes in its counters.
#[derive(Debug, Clone, Default)]
pub struct Change {
    /// Added to what is there.
    pub add: BTreeMap<Series, i64>,
    /// Put in place of what is there.
    pub put: BTreeMap<Series, String>,
    /// Put where nothing is there yet.
    pub first: BTreeMap<Series, String>,
    /// Taken out.
    pub drop: Vec<Series>,
}

/// Changes the counters of a textfile, the rest kept, under a lock beside it (PATH.lock), so the
/// runs of one producer never lose each other's counts. Counters start again from 0 after the
/// file is gone (a reboot of a directory in memory), which Prometheus' rate allows. Returns the
/// series taken out, those that were there.
pub fn count(path: &Path, change: Change) -> Result<Vec<Series>, Failure> {
    let mut name = path.as_os_str().to_owned();
    name.push(".lock");
    let failed = |error| Failure::file(&name, error);
    let lock = OpenOptions::new()
        .append(true)
        .create(true)
        .open(&name)
        .map_err(failed)?;
    lock.lock().map_err(failed)?;
    let mut values = parse(&files::read_textfile(path, None)?);
    for (series, n) in change.add {
        let held = values.get(&series).map_or("0", String::as_str);
        let held = number::parse_float(held).ok_or_else(|| {
            let what = format!("{held:?} is no count");
            Failure::file(path, io::Error::new(io::ErrorKind::InvalidData, what))
        })?;
        let sum = if held.fract() == 0.0 {
            (number::truncate(held) + n).to_string()
        } else {
            number::float_repr(held + number::float(n))
        };
        values.insert(series, sum);
    }
    values.extend(change.put);
    for (series, value) in change.first {
        values.entry(series).or_insert(value);
    }
    let mut dropped = change.drop;
    dropped.retain(|series| values.remove(series).is_some());
    files::write_atomic(path, &render(&values), 0o644)?;
    Ok(dropped)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_written_reads_back() {
        let hostile = Series::new("folder", &[("path", "a\"} 1\nb\\"), ("user", "김")]);
        let values = BTreeMap::from([
            (hostile, "1.5".to_owned()),
            (Series::new("up", &[]), "1".to_owned()),
        ]);
        assert_eq!(parse(&render(&values)), values);
    }
}
