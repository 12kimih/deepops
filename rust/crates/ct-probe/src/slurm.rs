//! Slurm's words: host lists, sizes, states, jobs, GRES.

use ct_site::Site;
use ct_slurm::accounting::id_lists;
use ct_slurm::hosts::{expand_ranges, hostlist, hostnames};
use ct_slurm::jobs::{
    Select, array_has, array_task_ids, array_tasks, expected_cpus, label, node_cpus, waiting_cpus,
};
use ct_slurm::order::{GpuOrder, SiteOrder, gpu_rank, qos_place, qos_tier};
use ct_slurm::pools::{self, By, Pool};
use ct_slurm::states::{JobState, NodeState, reason_family};
use ct_slurm::tres::Tres;
use ct_slurm::{Kind, Reply, gres, sizes};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::text::natural;

use super::{Answer, Call, counts, in_order};

/// The lists of a mapping, by their names.
fn lists(of: &Json) -> Vec<Pool> {
    let entries = of.as_map().into_iter().flatten();
    let texts = |list: &Json| {
        list.items()
            .iter()
            .map(|one| one.text().to_owned())
            .collect()
    };
    entries
        .map(|(name, list)| (name.to_owned(), texts(list)))
        .collect()
}

pub(super) fn answer(name: &str, call: &Call<'_>) -> Option<Answer> {
    let node = || NodeState::of(call.at(0));
    let job = || JobState::of(call.at(0));
    Some(Ok(match name {
        "expand_ranges" => match expand_ranges(call.text(0)) {
            Some(numbers) => numbers.into(),
            None => return Some(Err("no range".to_owned())),
        },
        "hostnames" => hostnames(call.text(0)).into(),
        "hostlist" => hostlist(&call.texts(0), natural).into(),
        "id_lists" => id_lists(call.texts(0).iter().map(String::as_str)).into(),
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
        "gpu_rank" => in_order(call.texts(0), |kind| gpu_rank(kind)),
        "gpu_order" => {
            let order = GpuOrder::of(call.at(1));
            in_order(call.texts(0), |kind| order.place(kind))
        }
        "pools_ordered" => {
            let (on, types) = (lists(call.at(0)), lists(call.at(1)));
            let has = |node: &str| {
                let own = types.iter().filter(|(name, _)| name == node);
                own.flat_map(|(_, types)| types)
                    .map(String::as_str)
                    .collect()
            };
            let without = call.texts(3);
            let without = |name: &str| without.iter().any(|one| one == name);
            let places = pools::ordered(&on, has, By::of(call.text(2)), natural, without);
            let named = places.into_iter().filter_map(|place| on.get(place));
            named
                .map(|(name, _)| name.clone())
                .collect::<Vec<_>>()
                .into()
        }
        "jobs_in_order" => {
            let order = SiteOrder::new(&Site::new(call.at(1).clone()), call.at(2));
            let mut jobs: Vec<&Json> = call.at(0).items().iter().collect();
            jobs.sort_by_cached_key(|job| order.record(job));
            Json::List(jobs.iter().map(|job| job.get("job_id").clone()).collect())
        }
        "pools_partitions" => {
            let parts = call.at(0).get("partitions").items();
            let nodes = call.at(1).find("nodes").map(Json::items);
            let none = std::collections::BTreeSet::new();
            pools::partitions(parts, nodes, By::of(call.text(2)), natural, &none).into()
        }
        "pools_without_gpus" => {
            let without: Vec<String> = pools::without_gpus(call.at(0)).into_iter().collect();
            without.into()
        }
        "pools_gpu_types" => {
            pools::gpu_types(&lists(call.at(0)), By::of(call.text(1)), natural).into()
        }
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
        "waiting_cpus" => waiting_cpus(call.at(0), call.at(1).items())
            .map_or(Json::Null, |(least, most)| {
                Json::List(vec![least.into(), most.into()])
            }),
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
