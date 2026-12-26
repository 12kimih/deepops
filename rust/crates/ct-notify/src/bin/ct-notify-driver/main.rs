//! The Rust side of what the judge asks of this crate's library: a line of JSON for each call,
//! `["name", argument, ...]`, answered with a line. `judge/driver.py` has the Python's under the
//! same names, and says what a call and an answer are.

mod call;
mod client;
mod look;
mod words;

use std::io::stdin;
use std::process::ExitCode;
use std::time::Duration;

use ct_notify::slack::Error;
use ct_sys::{output, signals};
use ct_text::Json;
use ct_text::json::{Style, dumps, object, parse};

use self::call::{Answer, Call, Held, No};
use self::client::{client, finds, sends};
use self::look::{card_answer, mail_answer, notice_answer};
use self::words::{rich_answer, text_answer};

fn answer(line: &str, held: &mut Held) -> Answer {
    let call = parse(line).map_err(|error| No::Said(error.to_string()))?;
    let (name, arguments) = call.items().split_first().unwrap_or((&Json::Null, &[]));
    let (name, call) = (name.text(), Call(arguments));
    match name {
        "client" => {
            held.client = Some(client(call.at(0)));
            return Ok(Json::Null);
        }
        "wait" => {
            let time = Duration::from_secs_f64(call.time(0).unwrap_or(0.0));
            return Ok(signals::sleep(time).map(|()| Json::Null)?);
        }
        _ => {}
    }
    if let Some(value) = rich_answer(name, &call).or_else(|| text_answer(name, &call)) {
        return Ok(value);
    }
    let found = card_answer(name, &call)
        .or_else(|| mail_answer(name, &call))
        .or_else(|| notice_answer(name, &call, held));
    if let Some(found) = found {
        return found;
    }
    if let Some(mut slack) = held.client.take() {
        let found = sends(name, &call, held, &mut slack).or_else(|| finds(name, &call, &mut slack));
        held.client = Some(slack);
        if let Some(found) = found {
            return found;
        }
    }
    Err(No::Said(format!("driver: no function {name}")))
}

fn main() -> ExitCode {
    let mut held = Held::default();
    for line in stdin().lines() {
        let Ok(line) = line else {
            return ExitCode::FAILURE;
        };
        let said = match answer(&line, &mut held) {
            Ok(value) => object([("ok", value)]),
            Err(No::Said(why)) => object([("no", why.into())]),
            Err(No::Slack(error)) => object([
                ("no", error.to_string().into()),
                (
                    "kind",
                    match &error {
                        Error::NoAnswer(_) => "NoAnswer",
                        Error::NotDelivered { .. } => "NotDelivered",
                        Error::Refused { .. } | Error::Host(_) => "Error",
                    }
                    .into(),
                ),
                ("code", error.code().map(str::to_owned).into()),
            ]),
        };
        if output::write(&(dumps(&said, Style::default()) + "\n")).is_err() {
            return ExitCode::FAILURE;
        }
    }
    ExitCode::SUCCESS
}
