//! What the judge asks of this crate's library (rust/judge/judge.py, Case.driver).
//!
//! A call is a line of JSON on standard input, `["name", argument, ...]`, its answer a line on
//! standard output. The functions and their arguments are those judge/driver.py has under the
//! same names.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt as _;
use std::path::Path;
use std::process::ExitCode;

use ct_hosts::login_procs::{
    Before, Named, Process, Sampled, describe, devices, end, named, remember, sample, slice_bytes,
};
use ct_sys::output;
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object, parse};

const PROC: &str = "/proc";

fn device_of(mount: &str) -> Option<u64> {
    fs::metadata(mount).ok().map(|own| own.dev())
}

fn number(value: Option<i64>) -> Json {
    value.into()
}

fn described(process: Process) -> Json {
    object([
        ("key", process.key.into()),
        ("pid", i64::from(process.pid).into()),
        ("uid", process.uid.into()),
        ("slice_uid", process.slice_uid.into()),
        ("comm", process.comm.into()),
        ("bytes", number(process.bytes)),
        ("keep", process.keep.into()),
        ("ended", process.ended.into()),
    ])
}

fn sampled(process: &Sampled) -> Json {
    let mut fields = Map::new();
    fields.insert("pid", i64::from(process.pid).into());
    fields.insert("comm", process.comm.as_str().into());
    fields.insert("bytes", number(process.bytes));
    fields.insert("keep", process.keep.into());
    if let Some(on) = process.on {
        fields.insert("on", on.into());
    }
    Json::Map(fields)
}

/// A sample as a call gives it.
fn samples(value: &Json) -> BTreeMap<String, Sampled> {
    let entries = value.as_map().map(Map::iter).into_iter().flatten();
    let read = |process: &Json| Sampled {
        pid: process
            .get("pid")
            .as_int()
            .and_then(|pid| pid.try_into().ok())
            .unwrap_or_default(),
        comm: process.get("comm").text().to_owned(),
        bytes: process.get("bytes").as_int(),
        keep: process.get("keep").truthy(),
        on: process.find("on").map(Json::truthy),
    };
    entries
        .map(|(key, process)| (key.to_owned(), read(process)))
        .collect()
}

fn before(value: &Json) -> Before {
    let bytes = value
        .get("bytes")
        .as_map()
        .map(Map::iter)
        .into_iter()
        .flatten();
    Before {
        bytes: bytes
            .map(|(key, bytes)| (key.to_owned(), bytes.as_int()))
            .collect(),
        slice: value.get("slice").as_int(),
    }
}

fn part(process: Named) -> Json {
    object([
        ("key", process.key.into()),
        ("pid", i64::from(process.pid).into()),
        ("comm", process.comm.into()),
        ("part", process.part.into()),
        ("measured", process.measured.into()),
    ])
}

fn answer(name: &str, arguments: &[Json]) -> Json {
    let at = |place: usize| arguments.get(place).unwrap_or(&Json::Null);
    let whole = |place| at(place).as_int().unwrap_or_default();
    let proc_root = Path::new(PROC);
    match name {
        "describe" => {
            let pid = u32::try_from(whole(0)).unwrap_or_default();
            describe(proc_root, pid).map_or(Json::Null, described)
        }
        "sample" => {
            let device = at(1).as_str().and_then(device_of);
            let found = sample(whole(0), proc_root, device);
            Json::Map(
                found
                    .iter()
                    .map(|(key, own)| (key.as_str(), sampled(own)))
                    .collect(),
            )
        }
        "named" => {
            let found = named(&samples(at(0)), at(1).as_int(), &before(at(2)));
            Json::List(found.into_iter().map(part).collect())
        }
        "remember" => {
            let kept = remember(&samples(at(0)), at(1).as_int());
            let bytes = kept
                .bytes
                .iter()
                .map(|(key, bytes)| (key.as_str(), number(*bytes)));
            object([
                ("bytes", Json::Map(bytes.collect())),
                ("slice", number(kept.slice)),
            ])
        }
        "slice_bytes" => {
            let root = Path::new("/sys/fs/cgroup");
            number(slice_bytes(whole(0), root, at(1).as_str()))
        }
        "devices" => {
            let mount = at(0).text();
            let found = devices(Path::new(mount), Path::new(at(1).text()));
            found.map_or(Json::Null, |(device, disk)| {
                Json::List(vec![(device_of(mount) == Some(device)).into(), disk.into()])
            })
        }
        "end" => match end(at(0).text(), whole(1), proc_root) {
            Ok(gone) => gone.into(),
            Err(why) => why.to_string().into(),
        },
        _ => Json::Null,
    }
}

fn main() -> ExitCode {
    let style = Style {
        sort_keys: true,
        ..Style::default()
    };
    for line in io::stdin().lines() {
        let Some(Json::List(call)) = line.ok().and_then(|line| parse(&line).ok()) else {
            return ExitCode::FAILURE;
        };
        let Some((name, arguments)) = call.split_first() else {
            return ExitCode::FAILURE;
        };
        let said = dumps(&answer(name.text(), arguments), style);
        if output::write(&(said + "\n")).is_err() {
            return ExitCode::FAILURE;
        }
    }
    ExitCode::SUCCESS
}
