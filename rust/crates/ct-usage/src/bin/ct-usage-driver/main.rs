//! The Rust side of what the judge asks of this crate's library: a line of JSON for each call,
//! `["name", argument, ...]`, answered with a line. `judge/driver.py` has the Python's under the
//! same names, and says what a call and an answer are.

mod disk;
mod idle;
mod io;
mod rules;

use std::io::stdin;
use std::process::ExitCode;
use std::time::Duration;

use ct_prom::api::Prometheus;
use ct_sys::output;
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::{Style, dumps, object, parse};

/// What a call gives, or why it gives nothing.
type Answer = Result<Json, String>;

/// The arguments of a call.
struct Call<'c>(&'c [Json]);

impl Call<'_> {
    fn at(&self, place: usize) -> &Json {
        self.0.get(place).unwrap_or(&Json::Null)
    }

    fn text(&self, place: usize) -> &str {
        self.at(place).text()
    }

    fn whole(&self, place: usize) -> i64 {
        self.at(place).as_int().unwrap_or_default()
    }

    fn float(&self, place: usize) -> f64 {
        self.at(place).as_float().unwrap_or_default()
    }

    fn prometheus(&self, place: usize) -> Prometheus {
        Prometheus::new(self.text(place), Duration::from_secs(30), "")
    }

    fn language(&self, place: usize) -> Language {
        if self.text(place) == "en" {
            Language::English
        } else {
            Language::Korean
        }
    }
}

fn answer(line: &str) -> Answer {
    let call = parse(line).map_err(|error| error.to_string())?;
    let (name, arguments) = call.items().split_first().unwrap_or((&Json::Null, &[]));
    let (name, call) = (name.text(), Call(arguments));
    let found = idle::answer(name, &call)
        .or_else(|| disk::answer(name, &call))
        .or_else(|| io::answer(name, &call))
        .or_else(|| rules::answer(name, &call));
    found.unwrap_or_else(|| Err(format!("driver: no function {name}")))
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
