//! The shared functions, called by the judge beside the Python's on the same made-up values.
//!
//! Reads a line of JSON for each call, `["name", argument, ...]`, and answers each with a line:
//! `{"ok": value}`, or `{"no": why}` where the function refuses. `rust/judge/probe.py` has the
//! same names for the Python's functions, and the values both are asked with.

mod storage;

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{self, Write as _, stdin};
use std::os::fd::AsFd as _;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::Value;
use ct_cli::plain::{Arg, Ended, Parser};
use ct_prom::textfile;
use ct_site::config::{Keys, Kind as ConfigKind, require};
use ct_site::facts::{Place, place};
use ct_site::people::People;
use ct_site::{Site, enforcement};
use ct_slurm::hosts::{expand_ranges, hostlist, hostnames};
use ct_slurm::jobs::{
    Cores, Defaults, Judged, Select, array_has, array_task_ids, array_tasks, expected_cpus,
    job_ends, label, node_cpus, off_default, partition_defaults,
};
use ct_slurm::order::{gpu_place, qos_place, qos_tier};
use ct_slurm::states::{JobState, NodeState, reason_family};
use ct_slurm::tres::Tres;
use ct_slurm::{Kind, Reply, cgroup, gres, gres_conf, sizes};
use ct_state::{OnFailure, Store};
use ct_sys::digest::{self, Algorithm};
use ct_sys::exits::{Failure, reason};
use ct_sys::files::{self, At, Entry, Hold, Identity};
use ct_sys::proc::{Failed, How, Raw};
use ct_sys::{blockdev, output, procfs, time};
use ct_term::measure::{self, Clock};
use ct_term::palette::Role;
use ct_term::theme::{Depth, Style as Look, Theme};
use ct_text::i18n::Language;
use ct_text::json::{Map, Style, dumps, object, parse};
use ct_text::text::{self, Part};
use ct_text::{Json, number};

type Answer = Result<Json, String>;

/// The files of a directory with what each holds.
fn listing(directory: &Path) -> io::Result<Json> {
    let mut found = BTreeMap::new();
    for entry in directory.read_dir()? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        found.insert(name, Json::from(fs::read_to_string(entry.path())?));
    }
    Ok(Json::Map(found.into_iter().collect()))
}

/// The directory of a call, beside the one the Python has.
fn own(call: &Call<'_>) -> PathBuf {
    PathBuf::from(format!("{}.rust", call.text(0)))
}

fn hold(call: &Call<'_>) -> Result<Json, Failure> {
    let path = own(call).join("a/state.json");
    let mut said = Vec::new();
    let ask = |who, said: &mut Vec<Json>| {
        files::hold(&path, who, Some(Duration::ZERO)).map(|held| match held {
            Hold::Ours(held) => {
                said.push("".into());
                Some(held)
            }
            Hold::Theirs(holder) => {
                said.push(holder.into());
                None
            }
        })
    };
    if *call.at(2) != Json::Null {
        let holder = files::hold(&path, call.text(2), None)?;
        ask(call.text(1), &mut said)?;
        drop(holder);
    }
    let _held = ask(call.text(1), &mut said)?;
    let left = listing(&own(call).join("a")).map_err(|error| Failure::file(&path, error))?;
    Ok(Json::List(vec![Json::List(said), left]))
}

fn state(call: &Call<'_>) -> Result<Json, ct_state::Error> {
    let directory = own(call).join("a");
    let path = directory.join("doc.json");
    let failed = |error| Failure::file(&path, error);
    if *call.at(1) != Json::Null {
        fs::create_dir_all(&directory).map_err(failed)?;
        files::write_atomic(&path, call.text(1), 0o600)?;
    }
    let store = Store::in_files();
    let mut said = vec![store.read(&path)?.unwrap_or(Json::Null)];
    for step in call.at(2).items() {
        let [key, value, fails, partial] =
            [0, 1, 2, 3].map(|i| step.items().get(i).unwrap_or(&Json::Null));
        let on_failure = if partial.truthy() {
            OnFailure::Keep
        } else {
            OnFailure::Forget
        };
        let changed = store.change(&path, 0o600, on_failure, |document| {
            document.insert(key.text(), value.clone());
            if fails.truthy() {
                return Err(ct_state::Error::Config("stopped".to_owned()));
            }
            Ok(())
        });
        said.push(match changed {
            Ok(()) => "changed".into(),
            Err(error) => error.to_string().into(),
        });
    }
    let left = if directory.exists() {
        listing(&directory).map_err(failed)?
    } else {
        Json::Map(Map::new())
    };
    Ok(Json::List(vec![Json::List(said), left]))
}

fn rename_seen(call: &Call<'_>) -> io::Result<Json> {
    let base = own(call);
    let (from, to) = (base.join("from"), base.join("to"));
    fs::create_dir_all(&from)?;
    fs::create_dir(&to)?;
    let entry = from.join("x");
    let write = |text| files::write_atomic(&entry, text, 0o600).map_err(io::Error::other);
    write("seen")?;
    let (source, target) = (File::open(&from)?, File::open(&to)?);
    let source_entry = At {
        directory: source.as_fd(),
        name: Path::new("x"),
    };
    let target_entry = At {
        directory: target.as_fd(),
        name: Path::new("y"),
    };
    let seen = Entry::hold(source_entry)?;
    let identity = Identity::from(&seen.metadata()?);
    if call.on(1) || call.on(2) {
        fs::remove_file(&entry)?;
    }
    if call.on(1) {
        write("another")?;
    }
    let moved = match files::rename_seen(source_entry, target_entry, identity) {
        Ok(moved) => moved.into(),
        Err(error) => ct_sys::exits::reason(&error).into(),
    };
    Ok(Json::List(vec![moved, listing(&from)?, listing(&to)?]))
}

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

fn natural(name: &str) -> Vec<Part> {
    text::natural(name)
}

fn counts(map: impl IntoIterator<Item = (String, i64)>) -> Json {
    Json::Map(map.into_iter().map(|(key, n)| (key, n.into())).collect())
}

/// What procfs reads in a file of a process, whatever its bytes.
fn process(call: &Call<'_>) -> io::Result<Json> {
    let root = own(call);
    let directory = root.join("7");
    fs::create_dir_all(&directory)?;
    let bytes: Vec<u8> = call
        .text(1)
        .chars()
        .filter_map(|c| u8::try_from(c).ok())
        .collect();
    File::create(directory.join("comm"))?.write_all(&bytes)?;
    let text = procfs::read(&directory.join("comm")).unwrap_or_default();
    let lines = procfs::lines(&text).map(Json::from).collect();
    Ok(Json::List(vec![
        text.as_str().into(),
        Json::List(lines),
        procfs::field(&text, "Name").into(),
        procfs::field(&text, "Uid").into(),
        procfs::uid(&text).into(),
        procfs::comm(&root, 7).into(),
        procfs::comm(&root, 8).into(),
    ]))
}

fn text_answer(name: &str, call: &Call<'_>) -> Option<Answer> {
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
        "natural" => in_order(call.texts(0), |name| natural(name)),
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

fn term_answer(name: &str, call: &Call<'_>) -> Option<Answer> {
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
                        (call.text(2).to_owned(), Look::Plain),
                        (call.text(3).to_owned(), Look::Plain),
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

fn slurm_answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    let node = || NodeState::of(call.at(0));
    let job = || JobState::of(call.at(0));
    Some(Ok(match name {
        "expand_ranges" => match expand_ranges(call.text(0)) {
            Some(numbers) => numbers.into(),
            None => return Some(Err("no range".to_owned())),
        },
        "hostnames" => hostnames(call.text(0)).into(),
        "hostlist" => hostlist(&call.texts(0), natural).into(),
        "size_parse" => match sizes::form(call.text(1)).map(|form| form.parse(call.text(0))) {
            Some(read) => return Some(read.map(Json::from).map_err(|error| error.to_string())),
            None => return Some(Err("no form".to_owned())),
        },
        "size_text" => sizes::text(call.int(0)).into(),
        "binary_round" => sizes::binary_round(call.int(0)).into(),
        "memory_mib" => sizes::memory_mib(call.text(0)).into(),
        "node_state" => object([
            ("class", node().class().into()),
            ("open", node().open().into()),
            ("full", node().full().into()),
            ("base", node().base().into()),
            ("drain", node().draining().into()),
            ("out", node().unavailable().into()),
        ]),
        "job_state" => object([
            ("code", job().code().into()),
            ("holds", job().holds().into()),
            ("active", job().active().into()),
        ]),
        "reason_family" => reason_family(call.text(0)).into(),
        "qos_tier" => qos_tier(call.text(0)).into(),
        "gpu_order" => in_order(call.texts(0), |kind| gpu_place(kind)),
        "qos_order" => in_order(call.texts(0), |qos| qos_place(qos, &call.texts(1))),
        "array_tasks" => array_tasks(call.text(0)).into(),
        "array_task_ids" => array_task_ids(call.text(0)).into(),
        "array_has" => array_has(call.text(0), call.int(1)).into(),
        "job_label" => label(call.at(0)).into(),
        "expected_cpus" => {
            let mut config = Reply::of(Kind::Config, Vec::new());
            config.data = call.at(2).clone();
            expected_cpus(call.at(0), call.int(1), Select::of(Some(&config))).into()
        }
        "job_node_cpus" => counts(node_cpus(call.at(0))),
        "gres_items" => {
            let item = |item: gres::Item| {
                Json::List(vec![
                    item.name.into(),
                    item.kind.into(),
                    item.count.into(),
                    item.extra.into(),
                ])
            };
            Json::List(gres::items(call.text(0)).into_iter().map(item).collect())
        }
        "node_gpus" => counts(gres::node_gpus(call.text(0))),
        "gres_indexes" => gres::indexes(call.text(0), "gpu")
            .into_iter()
            .collect::<Vec<i64>>()
            .into(),
        "tres" => {
            let tres = Tres::parse(call.text(0));
            Json::Map(
                tres.keys()
                    .map(|key| (key.to_owned(), tres.get(key).into()))
                    .collect::<Map>(),
            )
        }
        _ => return None,
    }))
}

fn site_answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    Some(Ok(match name {
        "order_key" => in_order(call.texts(0), |name| -> Place {
            place(name, &call.texts(1))
        }),
        "host_key" => {
            let site = Site::new(object([("hosts", call.at(1).clone())]));
            in_order(call.texts(0), |name| site.host_key(name))
        }
        "names" => {
            let names = ct_site::facts::names(call.text(0), call.text(1));
            return Some(names.map(|names| {
                names.map_or(Json::Map(Map::new()), |names| {
                    object([
                        ("name", names.name.into()),
                        ("title", names.title.into()),
                        ("title_ko", names.title_ko.into()),
                        ("guide", names.guide.into()),
                    ])
                })
            }));
        }
        "mode" => {
            let allowed = if call.on(1) {
                enforcement::Allowed::Any
            } else {
                enforcement::Allowed::On
            };
            let read = enforcement::Mode::read(call.at(0), "mode", "x.json", allowed);
            return Some(
                read.map(|mode| mode.to_string().into())
                    .map_err(|failure| failure.to_string()),
            );
        }
        "config" => {
            let needed = [("url", ConfigKind::Text), ("days", ConfigKind::Whole)];
            let optional = [
                ("share", ConfigKind::Number),
                ("part", ConfigKind::Fraction),
                ("level", ConfigKind::NumberOrNull),
                ("marks", ConfigKind::ListOrNull),
                ("on", ConfigKind::Flag),
                ("names", ConfigKind::List),
            ];
            let keys = Keys {
                needed: &needed,
                optional: &optional,
                retired: &["old"],
            };
            return Some(
                require(call.text(0), keys)
                    .map(Json::Map)
                    .map_err(|error| error.to_string()),
            );
        }
        "prom_parse" => {
            let values = textfile::parse(call.text(0));
            Json::Map(
                values
                    .into_iter()
                    .map(|(series, value)| {
                        (
                            textfile::line(&series.name, &series.labels, ""),
                            value.into(),
                        )
                    })
                    .collect(),
            )
        }
        "people" => {
            let site = Site::new(object([("service_uids", call.at(1).clone())]));
            let people = People::new(call.text(0), &site);
            let told = |uid: &Json| {
                let uid = uid.as_int().unwrap_or_default();
                Json::List(vec![
                    people.is_service(uid).into(),
                    people.is_person(uid).into(),
                ])
            };
            Json::List(call.at(2).items().iter().map(told).collect())
        }
        "between" => {
            let site = Site::new(object([("service_uids", call.at(2).clone())]));
            let whole = |place| call.at(place).as_int().unwrap_or_default();
            let people = People::between(whole(0), whole(1), &site);
            let told = |uid: &Json| people.is_person(uid.as_int().unwrap_or_default()).into();
            Json::List(call.at(3).items().iter().map(told).collect())
        }
        "disk" => {
            let (mount, sys) = (Path::new(call.text(0)), Path::new(call.text(1)));
            let disk = blockdev::disk_of(mount, sys).unwrap_or_else(|why| why.to_string());
            Json::List(vec![
                disk.into(),
                blockdev::whole_disk_of(mount, sys).into(),
            ])
        }
        "device_name" => blockdev::device_name(Path::new(call.text(0)), call.text(1)).into(),
        "partition_defaults" => {
            let told = |(name, of): (String, Defaults)| {
                let said = [
                    ("DefCpuPerGPU", of.cpu_per_gpu),
                    ("DefMemPerCPU", of.mem_per_cpu),
                    ("DefMemPerGPU", of.mem_per_gpu),
                ];
                let said = said.into_iter().filter(|&(_, n)| n != 0);
                (
                    name,
                    Json::Map(said.map(|(key, n)| (key, n.into())).collect()),
                )
            };
            Json::Map(
                partition_defaults(call.text(0))
                    .into_iter()
                    .map(told)
                    .collect(),
            )
        }
        "off_default" => {
            let nodes = Reply::of(Kind::Nodes, call.at(2).items().to_vec());
            let mut config = Reply::of(Kind::Config, Vec::new());
            config.data = call.at(3).clone();
            let off = off_default(
                call.at(0),
                &partition_defaults(call.text(1)),
                &Cores::of(&nodes, Select::of(Some(&config))),
                Judged {
                    gpu_jobs: call.on(4),
                    cpu_jobs: call.on(5),
                },
            );
            let shares = [("cpu", off.cpu), ("memory", off.memory)].into_iter();
            Json::Map(
                shares
                    .filter_map(|(what, share)| Some((what, share?.into())))
                    .collect(),
            )
        }
        "job_ends" => {
            let ends = job_ends(call.at(0).items()).into_iter();
            Json::Map(ends.map(|(node, end)| (node, end.into())).collect())
        }
        "hold" => return Some(hold(call).map_err(|error| error.to_string())),
        "state" => return Some(state(call).map_err(|error| error.to_string())),
        "process" => return Some(process(call).map_err(|error| error.to_string())),
        "strerror" => {
            let code = call
                .at(0)
                .as_int()
                .and_then(|code| i32::try_from(code).ok());
            reason(&io::Error::from_raw_os_error(code.unwrap_or_default())).into()
        }
        "rename_seen" => return Some(rename_seen(call).map_err(|error| error.to_string())),
        "count_series" => {
            // A file of its own, beside the one the Python wrote.
            let path = PathBuf::from(format!("{}.rust", call.text(0)));
            let read = |i| textfile::parse(call.text(i));
            if let Err(error) = files::write_atomic(&path, call.text(1), 0o600) {
                return Some(Err(error.to_string()));
            }
            let change = textfile::Change {
                add: read(2)
                    .into_keys()
                    .map(|series| (series, call.int(3)))
                    .collect(),
                put: read(4),
                first: read(5),
                drop: read(6).into_keys().collect(),
            };
            let dropped = match textfile::count(&path, change) {
                Ok(dropped) => dropped,
                Err(error) => return Some(Err(error.to_string())),
            };
            let line = |series: textfile::Series| {
                Json::from(textfile::line(&series.name, &series.labels, ""))
            };
            Json::List(vec![
                std::fs::read_to_string(&path).unwrap_or_default().into(),
                Json::List(dropped.into_iter().map(line).collect()),
            ])
        }
        // Asked by hand, not by the judge: whether our client takes a server and its certificate
        // from this host (PORTING.md, Before a site's switch).
        "reach" => {
            let answer = ct_web::Client::new(Duration::from_secs(10)).get(call.text(0), &[], &[]);
            let answer = answer.map(|answer| i64::from(answer.status).into());
            return Some(answer.map_err(|error| error.to_string()));
        }
        "prom_render" => textfile::render(&textfile::parse(call.text(0))).into(),
        "label_value" => textfile::label_value(call.text(0)).into(),
        _ => return None,
    }))
}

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

fn tree_answer(name: &str, call: &Call<'_>) -> Option<Answer> {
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
        "network_fstype" => ct_walk::is_network(call.text(0)).into(),
        "unescaped" => ct_walk::unescaped(call.text(0)).into(),
        "clock_known" => {
            let clock = if call.on(1) {
                ct_walk::Clock::Access
            } else {
                ct_walk::Clock::Modification
            };
            let known = ct_walk::clock_known(Path::new(call.text(0)), clock, call.text(2));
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

fn answer(line: &str) -> Answer {
    let call = parse(line).map_err(|error| format!("probe: {error}"))?;
    let (name, arguments) = call.items().split_first().ok_or("probe: an empty call")?;
    let (name, call) = (name.text(), Call(arguments));
    let found = text_answer(name, &call)
        .or_else(|| term_answer(name, &call))
        .or_else(|| slurm_answer(name, &call))
        .or_else(|| site_answer(name, &call))
        .or_else(|| tree_answer(name, &call))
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
