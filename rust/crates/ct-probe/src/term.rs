//! Widths, colours, the keys of the live view and dates.

use ct_sys::time;
use ct_term::measure::{self, Clock};
use ct_term::palette::Role;
use ct_term::theme::{Depth, Style, Theme};

use super::{Answer, Call, count, strings};

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    let theme = |depth| {
        Theme::new(
            ct_term::palette::Flavour::named(call.text(0)).unwrap_or_default(),
            depth,
            false,
            100,
        )
    };
    Some(Ok(match name {
        "width" => count(measure::width(call.text(0))),
        "truncated" => measure::truncated(call.text(0), call.size(1))
            .into_owned()
            .into(),
        "wrap" => measure::wrap(call.text(0), call.size(1)).into(),
        "balanced" => measure::balanced(call.text(0), call.size(1)).into(),
        "duration" => measure::duration(
            call.int(0),
            if call.on(1) {
                Clock::Short
            } else {
                Clock::Full
            },
        )
        .into(),
        "span" => measure::span(call.int(0), call.language(1)).into(),
        "size" => measure::size(call.float(0)).into(),
        "count" => measure::count(call.float(0), "개", call.language(1)).into(),
        "files" => measure::files(call.float(0), call.language(1)).into(),
        "paint" => {
            let depth = match call.int(1) {
                24 => Depth::Direct,
                16 => Depth::Sixteen,
                _ => Depth::Indexed,
            };
            let theme = theme(Some(depth));
            let roles = [
                Role::Text,
                Role::Head,
                Role::Rule,
                Role::Own,
                Role::Ok,
                Role::Warn,
                Role::Hot,
                Role::Crit,
                Role::Acc,
            ];
            strings(&roles.map(|role| theme.paint(role, "x")))
        }
        "bar" => theme(None)
            .painted_bar(call.int(1), call.int(2), call.size(3), None)
            .into(),
        "note" => {
            let mut theme = theme(None);
            theme.cols = call.size(1);
            theme
                .note(
                    &[
                        (call.text(2).to_owned(), Style::Plain),
                        (call.text(3).to_owned(), Style::Plain),
                    ],
                    2,
                    2,
                )
                .into()
        }
        "keys" => strings(&ct_term::live::keys_in(call.text(0).as_bytes())),
        "moved" => count(ct_term::live::moved(
            Some(call.text(0)),
            call.size(1),
            call.size(2),
            call.size(3),
        )),
        "minute" => time::minute(time::local(call.int(0))).into(),
        "midnight" => time::midnight(time::local(call.int(0)).date()).into(),
        "zoned_second" => time::zoned_second(call.int(0)).into(),
        "week" => time::week(time::local(call.int(0))).into(),
        "weekday_minute" => time::weekday_minute(time::local(call.int(0)), call.language(1)).into(),
        "moment" => time::moment(
            time::local(call.int(0)),
            time::local(call.int(1)),
            time::OtherDay::Date,
        )
        .into(),
        _ => return None,
    }))
}
