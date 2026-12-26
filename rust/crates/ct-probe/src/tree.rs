//! Plain command lines, control groups, gres.conf and trees of files.

use std::path::Path;

use ct_cli::Value;
use ct_cli::plain::{Arg, Ended, Parser};
use ct_prom::textfile;
use ct_slurm::{cgroup, gres_conf};
use ct_text::{Json, number};

use super::{Answer, Call};

/// A parser made of a description both languages read: its arguments and subcommands.
fn plain_parser(name: &str, spec: &Json) -> Parser {
    let leaked = |value: &Json| -> &'static str { String::leak(value.text().to_owned()) };
    let all = |value: &Json| -> &'static [&'static str] {
        Vec::leak(value.items().iter().map(leaked).collect())
    };
    let arg = |spec: &Json| {
        let (flags, kind) = (all(spec.get("flags")), spec.get("kind").text());
        let mut arg = match kind {
            "flag" => Arg::flag(flags),
            "option" => Arg::option(flags),
            "optional" => Arg::word_or(leaked(spec.get("name")), leaked(spec.get("default"))),
            _ => Arg::word(leaked(spec.get("name"))),
        };
        arg = arg.help(leaked(spec.get("help")));
        if spec.find("metavar").is_some() {
            arg = arg.metavar(leaked(spec.get("metavar")));
        }
        if spec.find("choices").is_some() {
            arg = arg.choices(all(spec.get("choices")));
        }
        if spec.get("int").truthy() {
            arg = arg.checked("int", |text| number::parse_int(text).is_some());
        }
        if kind == "option" && spec.find("default").is_some() {
            arg = arg.default(leaked(spec.get("default")));
        }
        if spec.get("required").truthy() {
            arg.required()
        } else {
            arg
        }
    };
    let parser = Parser::new(
        name,
        leaked(spec.get("description")),
        spec.get("args").items().iter().map(arg).collect(),
    );
    let parser = parser.exclusive(all(spec.get("exclusive")));
    let subs: Vec<_> = spec
        .get("subs")
        .items()
        .iter()
        .map(|sub| {
            (
                leaked(sub.get("name")),
                leaked(sub.get("help")),
                plain_parser("", sub),
            )
        })
        .collect();
    if subs.is_empty() {
        parser
    } else {
        parser.subcommands("command", subs)
    }
}

fn plain(call: &Call<'_>) -> Answer {
    let given = plain_parser("prog", call.at(0)).values(&call.texts(1));
    let value = |value: &Value| match value {
        Value::On(on) => Json::Bool(*on),
        Value::Text(text) => text.as_str().into(),
    };
    match given {
        Ok(given) => {
            let mut values: Vec<_> = given
                .iter()
                .map(|(name, own)| (name.to_owned(), value(own)))
                .collect();
            values.sort_by(|a, b| a.0.cmp(&b.0));
            Ok(Json::Map(values.into_iter().collect()))
        }
        Err(Ended::Help(text)) => Ok(text.into()),
        Err(Ended::Wrong(why)) => Err(why),
    }
}

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    Some(Ok(match name {
        "plain" => return Some(plain(call)),
        "cgroup" => match cgroup::classify(call.text(0)) {
            cgroup::Place::Job(keys) => Json::List(vec!["job".into(), keys.into()]),
            cgroup::Place::Slurm => Json::List(vec!["slurm".into(), Json::List(Vec::new())]),
            cgroup::Place::Outside => Json::List(vec!["none".into(), Json::List(Vec::new())]),
            cgroup::Place::Unreadable => Json::List(vec!["bad".into(), Json::List(Vec::new())]),
        },
        "job_path" => cgroup::job_path(call.text(0)).into(),
        "job_owner" => {
            let uids: Vec<u32> = call
                .at(0)
                .items()
                .iter()
                .filter_map(|n| u32::try_from(n.as_int()?).ok())
                .collect();
            i64::from(cgroup::owner(&uids)).into()
        }
        "gres_files" => match gres_conf::files(call.text(0)) {
            Some(files) => files.into(),
            None => return Some(Err("no list".to_owned())),
        },
        "gres_lines" => {
            let (lines, detect) = gres_conf::node_lines(call.text(0), call.text(1));
            let line = |line: gres_conf::Line| {
                Json::Map(
                    line.into_iter()
                        .map(|(key, value)| (key, value.into()))
                        .collect(),
                )
            };
            Json::List(vec![
                Json::List(lines.into_iter().map(line).collect()),
                detect.into(),
            ])
        }
        "autodetect" => {
            let types = call.texts(1);
            gres_conf::autodetect_type(
                call.text(0),
                &types.iter().map(String::as_str).collect::<Vec<_>>(),
            )
            .into()
        }
        "network_fstype" => ct_sys::mounts::is_network(call.text(0)).into(),
        "unescaped" => ct_sys::mounts::unescaped(call.text(0)).into(),
        "clock_known" => {
            let clock = if call.on(1) {
                ct_walk::Clock::Access
            } else {
                ct_walk::Clock::Modification
            };
            let known = ct_walk::clock_known(
                Path::new(call.text(0)),
                clock,
                &ct_sys::mounts::Table::of(call.text(2).as_bytes()),
            );
            Json::List(vec![known.known.into(), known.why.into()])
        }
        "folders" => {
            let mut folders = ct_walk::Folders::new(&call.texts(0));
            for file in call.at(1).items() {
                let [path, owner, size, used] =
                    [0, 1, 2, 3].map(|i| file.items().get(i).unwrap_or(&Json::Null));
                let used = used.as_float().unwrap_or(0.0);
                match size.as_int() {
                    None => folders.touch(path.text(), used),
                    Some(size) => folders.add(path.text(), owner.as_str(), size, used),
                }
            }
            let ranked = folders.ranked(2e9, call.int(2), call.size(3));
            let values =
                ct_walk::candidate_values("home", &ranked, 2e9, &folders.sized(call.size(3)));
            let under = folders
                .under("/home/a")
                .into_iter()
                .map(|(name, used)| (name, used.into()))
                .collect();
            Json::List(vec![textfile::render(&values).into(), Json::Map(under)])
        }
        "project_values" => {
            let uses = call
                .at(0)
                .as_map()
                .into_iter()
                .flatten()
                .map(|(name, used)| (name.to_owned(), used.as_float().unwrap_or(0.0)));
            textfile::render(&ct_walk::project_values(
                "home",
                &uses.collect(),
                call.int(1),
            ))
            .into()
        }
        "hexed" => ct_state::hexed(call.text(0)).into(),
        _ => return None,
    }))
}
