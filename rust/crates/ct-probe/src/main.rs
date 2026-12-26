//! The shared functions, called by the judge beside the Python's on the same made-up values.
//!
//! Reads a line of JSON for each call, `["name", argument, ...]`, and answers each with a line:
//! `{"ok": value}`, or `{"no": why}` where the function refuses. `rust/judge/probe.py` has the
//! same names for the Python's functions, and the values both are asked with.

mod on_disk;
mod site;
mod slurm;
mod storage;
mod term;
mod text;
mod tree;

use std::io::stdin;
use std::process::ExitCode;

use ct_sys::output;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::{Style, dumps, object, parse};

type Answer = Result<Json, String>;

/// The arguments of a call, each read as its function needs it.
struct Call<'a>(&'a [Json]);

impl Call<'_> {
    fn at(&self, i: usize) -> &Json {
        self.0.get(i).unwrap_or(&Json::Null)
    }

    fn text(&self, i: usize) -> &str {
        self.at(i).text()
    }

    fn int(&self, i: usize) -> i64 {
        self.at(i).as_int().unwrap_or_default()
    }

    fn float(&self, i: usize) -> f64 {
        self.at(i).as_float().unwrap_or_default()
    }

    fn size(&self, i: usize) -> usize {
        usize::try_from(self.int(i)).unwrap_or_default()
    }

    fn on(&self, i: usize) -> bool {
        self.at(i).truthy()
    }

    fn texts(&self, i: usize) -> Vec<String> {
        self.at(i)
            .items()
            .iter()
            .map(|item| item.text().to_owned())
            .collect()
    }

    fn language(&self, i: usize) -> Language {
        if self.text(i) == "en" {
            Language::English
        } else {
            Language::Korean
        }
    }
}

fn count(n: usize) -> Json {
    i64::try_from(n).unwrap_or(i64::MAX).into()
}

fn strings<T: AsRef<str>>(items: &[T]) -> Json {
    Json::List(items.iter().map(|item| item.as_ref().into()).collect())
}

/// The items put in an order, as the Python's sort by the same key leaves them.
fn in_order<K: Ord>(mut names: Vec<String>, key: impl FnMut(&String) -> K) -> Json {
    names.sort_by_cached_key(key);
    names.into()
}

fn counts(map: impl IntoIterator<Item = (String, i64)>) -> Json {
    Json::Map(map.into_iter().map(|(key, n)| (key, n.into())).collect())
}

fn answer(line: &str) -> Answer {
    let call = parse(line).map_err(|error| format!("probe: {error}"))?;
    let (name, arguments) = call.items().split_first().ok_or("probe: an empty call")?;
    let (name, call) = (name.text(), Call(arguments));
    let found = text::answer(name, &call)
        .or_else(|| term::answer(name, &call))
        .or_else(|| slurm::answer(name, &call))
        .or_else(|| site::answer(name, &call))
        .or_else(|| tree::answer(name, &call))
        .or_else(|| storage::answer(name, &call));
    found.unwrap_or_else(|| Err(format!("probe: no function {name}")))
}

fn main() -> ExitCode {
    for line in stdin().lines() {
        let Ok(line) = line else {
            return ExitCode::FAILURE;
        };
        let said = match answer(&line) {
            Ok(value) => object([("ok", value)]),
            Err(why) => object([("no", why.into())]),
        };
        if output::write(&(dumps(&said, Style::default()) + "\n")).is_err() {
            return ExitCode::FAILURE;
        }
    }
    ExitCode::SUCCESS
}
