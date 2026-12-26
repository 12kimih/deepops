//! Characters, numbers, strings, JSON and the failures of programs.

use std::time::Duration;

use ct_sys::digest::{self, Algorithm};
use ct_sys::proc::{Failed, How, Raw};
use ct_text::json::{Style, dumps, parse};
use ct_text::{Json, number, text};

use super::{Answer, Call, in_order, strings};

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    let refused = |what: &str| Err(what.to_owned());
    Some(Ok(match name {
        "json" => return Some(parse(call.text(0)).map_err(|error| error.to_string())),
        "dumps" => {
            let indent = call.at(1).as_int().and_then(|n| usize::try_from(n).ok());
            dumps(
                call.at(0),
                Style {
                    indent,
                    unicode: call.on(2),
                    sort_keys: call.on(3),
                },
            )
            .into()
        }
        "printable" => call.at(0).clone().printable(),
        "of_file" => {
            let bytes = call.at(0).items().iter().filter_map(Json::as_int);
            return Some(
                text::of_file(bytes.filter_map(|n| u8::try_from(n).ok()).collect())
                    .map(Json::from)
                    .map_err(|error| error.to_string()),
            );
        }
        "digest" => Algorithm::named(call.text(0))
            .map(|algorithm| digest::hex(algorithm, call.text(1).as_bytes()))
            .into(),
        "digest_read" => Algorithm::named(call.text(0))
            .and_then(|algorithm| digest::hex_of(algorithm, call.text(1).as_bytes()).ok())
            .into(),
        "repr" => call.at(0).repr().into(),
        "float_repr" => number::float_repr(call.float(0)).into(),
        "general" => number::general(call.float(0), call.size(1)).into(),
        "round" => number::round(call.float(0)).into(),
        "round_to" => number::round_to(call.float(0), call.size(1)).into(),
        "floor_div" => match number::floor_div(call.int(0), call.int(1)) {
            Some(n) => n.into(),
            None => return Some(refused("zero")),
        },
        "grouped" => number::grouped(call.int(0)).into(),
        "parse_int" => match number::parse_int(call.text(0)) {
            Some(n) => n.into(),
            None => return Some(refused("no int")),
        },
        "parse_float" => match number::parse_float(call.text(0)) {
            Some(n) => n.into(),
            None => return Some(refused("no float")),
        },
        "strip" => text::strip(call.text(0)).into(),
        "word_characters" => {
            let of_words = call.text(0).chars().filter(|&c| ct_text::chars::is_word(c));
            of_words.collect::<String>().into()
        }
        "words" => strings(&text::words(call.text(0))),
        "lines" => strings(&text::lines(call.text(0))),
        "glob" => text::glob_matches(call.text(0), call.text(1)).into(),
        "reason" => {
            let code = i32::try_from(call.int(0)).unwrap_or(0);
            ct_sys::exits::reason(&std::io::Error::from_raw_os_error(code)).into()
        }
        "shell_words" => {
            return Some(
                text::shell_words(call.text(0))
                    .map(Json::from)
                    .map_err(|error| error.to_string()),
            );
        }
        "natural" => in_order(call.texts(0), |name| text::natural(name)),
        "failed" => {
            let number = call.int(2);
            let how = match call.text(1) {
                "ended" => How::Ended(Raw {
                    status: i32::try_from(number).unwrap_or_default(),
                    stdout: Vec::new(),
                    stderr: Vec::new(),
                }),
                "timeout" => How::Timeout(Duration::from_secs(number.unsigned_abs())),
                _ => How::NotStarted(std::io::Error::from_raw_os_error(
                    i32::try_from(number).unwrap_or_default(),
                )),
            };
            let argv = call.texts(0);
            Failed { argv, how }.to_string().into()
        }
        _ => return None,
    }))
}
