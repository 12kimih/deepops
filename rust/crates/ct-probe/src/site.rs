//! The site's facts and configs, the textfiles, and what a function leaves in files.

use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_prom::textfile;
use ct_site::config::{Keys, Kind as ConfigKind, require};
use ct_site::facts::{Place, place};
use ct_site::people::{People, Services};
use ct_site::{Site, enforcement};
use ct_slurm::jobs::{Cores, Defaults, Judged, Select, job_ends, off_default, partition_defaults};
use ct_slurm::placing;
use ct_slurm::read::{Renamed, own_partition, parse};
use ct_slurm::{Kind, Reply};
use ct_sys::exits::reason;
use ct_sys::{blockdev, files};
use ct_text::Json;
use ct_text::json::{Map, object};

use super::on_disk::{hold, mount_at, process, rename_seen, state};
use super::{Answer, Call, in_order};

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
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
            let Some(services) = Services::of(call.at(1)) else {
                return Some(Ok(Json::Null));
            };
            let people = People::new(call.text(0), services);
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
            let services = Services::of(call.at(2)).unwrap_or(Services::Unknown);
            let whole = |place| call.at(place).as_int().unwrap_or_default();
            let people = People::between(whole(0), whole(1), services);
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
                    ("DefMemPerNode", of.mem_per_node),
                ];
                let said = said
                    .into_iter()
                    .filter_map(|(key, n)| Some((key, n?.into())));
                (name, Json::Map(said.collect()))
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
                &partition_defaults(call.text(1))
                    .into_iter()
                    .map(|(name, own)| (name, own.over(Defaults::of_cluster(Some(&config)))))
                    .collect(),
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
        "own_partition" => own_partition(call.text(0), &Renamed::of(call.at(1))).into(),
        "job_unrunnable" => placing::unrunnable(call.at(0), call.at(1).items()).into(),
        "of_before" => placing::of_before(call.at(0), call.at(1).as_float().unwrap_or(0.0)).into(),
        "elsewhere" => {
            let to = placing::elsewhere(call.at(0), call.at(1).items(), call.at(2));
            Json::List(to.into_iter().map(Json::from).collect())
        }
        "one_pool" => {
            let kinds = [Kind::Partitions, Kind::Nodes, Kind::Jobs, Kind::Accounting];
            let kind = kinds.into_iter().find(|kind| kind.name() == call.text(0));
            match parse(kind.unwrap_or(Kind::Jobs), call.text(1), "") {
                Ok(reply) => Json::List(reply.records().to_vec()),
                Err(error) => return Some(Err(error.to_string())),
            }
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
        "mount_at" => return Some(mount_at(call).map_err(|error| error.to_string())),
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
