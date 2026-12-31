//! What the mail shows, read from Prometheus.

use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::LazyLock;

use ct_notify::alert_notices::place;
use ct_notify::alert_time as unix;
use ct_prom::Prometheus;
use ct_prom::api::{At, Error, value};
use ct_site::Site;
use ct_site::facts::Place;
use ct_sys::time;
use ct_text::Json;
use ct_text::number::truncate;
use indexmap::{IndexMap, IndexSet};
use regex::Regex;

use super::{Level, Said};
use crate::figures::with_commas;

/// How many of the alerts of one name are told.
const EXAMPLES: usize = 5;
const NONE: &str = "-";

/// `f"{value:,.1f} KiB"`: bytes in the unit that suits them.
pub fn size(bytes: f64) -> String {
    let mut value = bytes;
    for unit in ["B", "KiB", "MiB", "GiB", "TiB"] {
        if value.abs() < 1024.0 {
            return format!("{} {unit}", with_commas(value, 1));
        }
        value /= 1024.0;
    }
    format!("{} PiB", with_commas(value, 1))
}

fn percent(part: f64) -> String {
    format!("{:.1}%", 100.0 * part)
}

/// The values of an instant query by a label.
fn by(api: &Prometheus, expression: &str, label: &str) -> Result<BTreeMap<String, f64>, Error> {
    let samples = api.query(expression, At::Now)?;
    let pair = |sample: &Json| {
        let key = sample.dig(&["metric", label]).text().to_owned();
        (key, value(sample).unwrap_or(0.0))
    };
    Ok(samples.iter().map(pair).collect())
}

/// The values of an instant query by two labels.
fn by_two(
    api: &Prometheus,
    expression: &str,
    labels: [&str; 2],
) -> Result<IndexMap<[String; 2], f64>, Error> {
    let samples = api.query(expression, At::Now)?;
    let pair = |sample: &Json| {
        let key = labels.map(|label| sample.dig(&["metric", label]).text().to_owned());
        (key, value(sample).unwrap_or(0.0))
    };
    Ok(samples.iter().map(pair).collect())
}

/// A text with each duration Prometheus wrote in it in two units at most, as an alert's message has
/// them: "3h 12m 5s" is "3h 12m".
fn rounded(text: &str) -> Cow<'_, str> {
    // A duration as humanizeDuration writes it, past its first two units.
    static FINE: LazyLock<Option<Regex>> =
        LazyLock::new(|| Regex::new(r"\b(\d+d \d+h|\d+h \d+m|\d+m)(?: \d+[ms])+\b").ok());
    match &*FINE {
        Some(fine) => fine.replace_all(text, "$1"),
        None => text.into(),
    }
}

/// What fires now, the worst first, those of one title together, each since when. Those that ask for
/// nothing and those of a person's own state are left out, as the alert channel leaves them out: the
/// mail may go to people outside.
pub(super) fn alerts(api: &Prometheus) -> Result<Vec<Said>, Error> {
    let reply = api.read("/api/v1/alerts", &[])?;
    let site = Site::load();
    let mut found: BTreeMap<(bool, String), BTreeSet<(Place, String)>> = BTreeMap::new();
    for alert in reply.dig(&["data", "alerts"]).items() {
        let label = |name: &str| alert.dig(&["labels", name]).text();
        let severity = label("severity");
        // The heartbeat, of no severity, is no alert.
        if alert.get("state").text() != "firing" || severity == "none" {
            continue;
        }
        if !matches!(severity, "warning" | "critical") || label("class") == "user" {
            continue;
        }
        let name = label("alertname");
        let or_name = |key: &str| match alert.dig(&["annotations", key]).text() {
            "" => name,
            said => said,
        };
        let since = unix(alert.get("activeAt").text()).unwrap_or(0);
        let since = time::minute(time::local(since));
        let same = found
            .entry((severity != "critical", or_name("title").to_owned()))
            .or_default();
        let said = format!("{} ({since}부터)", rounded(or_name("summary")));
        same.insert((site.host_key(place(alert)), said));
    }
    let one = |((mild, what), said): ((bool, String), BTreeSet<(Place, String)>)| {
        // Two hosts' in the same words are told once, where the first stands.
        let said: IndexSet<String> = said.into_iter().map(|(_, text)| text).collect();
        let count = said.len();
        let mut lines: Vec<String> = said.into_iter().take(EXAMPLES).collect();
        if count > EXAMPLES {
            lines.push(format!("외 {}건", count - EXAMPLES));
        }
        Said {
            level: if mild {
                Level::Warning
            } else {
                Level::Critical
            },
            what,
            detail: lines.join("\n"),
        }
    };
    Ok(found.into_iter().map(one).collect())
}

/// A filesystem: where, its size, its room, and the part of its files used.
fn space_row(place: &str, total: f64, free: f64, files: Option<f64>) -> Vec<String> {
    vec![
        place.to_owned(),
        size(total),
        size(total - free),
        size(free),
        percent(1.0 - free / total),
        files.map_or_else(|| NONE.to_owned(), percent),
    ]
}

/// Each shared filesystem once (a bind of it has its size and its room), then the mounts of the
/// machines that are no compute node.
pub(super) fn storage(api: &Prometheus, mounts: &[String]) -> Result<Vec<Vec<String>>, Error> {
    let labels = ["device", "mountpoint"];
    let total = by_two(api, "mount:shared_size_bytes:max", labels)?;
    let free = by_two(api, "mount:shared_avail_bytes:min", labels)?;
    let expression = "1 - mount:shared_files_free:min / mount:shared_files:max";
    let files = by_two(api, expression, labels)?;
    let mut places: Vec<_> = total.iter().collect();
    places.sort_by(|([_, a], _), ([_, b], _)| {
        let length = |mount: &String| mount.chars().count();
        length(a).cmp(&length(b)).then_with(|| a.cmp(b))
    });
    let (mut seen, mut rows): (Vec<(&str, f64)>, Vec<_>) = (Vec::new(), Vec::new());
    for (key, total) in places {
        let [device, mount] = key;
        let same = (device.as_str(), *total);
        let Some(free) = free
            .get(key)
            .filter(|_| *total > 0.0 && !seen.contains(&same))
        else {
            continue;
        };
        seen.push(same);
        rows.push(space_row(mount, *total, *free, files.get(key).copied()));
    }
    if mounts.is_empty() {
        return Ok(rows);
    }
    let pick: Vec<String> = mounts
        .iter()
        .map(|mount| mount.replace('/', "[/]"))
        .collect();
    let pick = pick.join("|");
    let select = format!("{{mountpoint=~\"{pick}\",fstype!~\"tmpfs|rootfs|overlay\"}}");
    let labels = ["host", "mountpoint"];
    let of = |metric: &str| format!("node_filesystem_{metric}{select}");
    let total = by_two(api, &of("size_bytes"), labels)?;
    let free = by_two(api, &of("avail_bytes"), labels)?;
    let expression = format!("1 - {} / {}", of("files_free"), of("files"));
    let files = by_two(api, &expression, labels)?;
    let mut places: Vec<_> = total.iter().collect();
    let site = Site::load();
    places.sort_by_cached_key(|([host, mount], _)| (site.host_key(host), mount.as_str()));
    for (key, total) in places {
        if let Some(free) = free.get(key).filter(|_| *total > 0.0) {
            let place = key.join(":");
            rows.push(space_row(&place, *total, *free, files.get(key).copied()));
        }
    }
    Ok(rows)
}

/// The nodes and the jobs by state.
#[derive(Default)]
pub(super) struct Slurm {
    pub(super) nodes: Vec<Vec<String>>,
    pub(super) jobs: Vec<Vec<String>>,
}

pub(super) fn slurm(api: &Prometheus) -> Result<Slurm, Error> {
    let states = by(
        api,
        "count by (state) (max by (node, state) (slurm_node_state) == 1)",
        "state",
    )?;
    let mut jobs = Vec::new();
    for (title, metric) in [
        ("실행 중", "slurm_jobs_running"),
        ("대기 중", "slurm_jobs_pending"),
    ] {
        // One series, whatever labels it has.
        let samples = api.query(&format!("max by (job) ({metric})"), At::Now)?;
        if let Some(count) = samples.first().and_then(value) {
            jobs.push(vec![title.to_owned(), truncate(count).to_string()]);
        }
    }
    let node = |(state, count): (String, f64)| vec![state, truncate(count).to_string()];
    Ok(Slurm {
        nodes: states.into_iter().map(node).collect(),
        jobs,
    })
}

/// The machines that are no compute node: up, load, memory, time since the boot.
pub(super) fn machines(
    api: &Prometheus,
    nodes: &[String],
    now: f64,
) -> Result<Vec<Vec<String>>, Error> {
    let up = by(api, "max by (host) (up{module=\"node-exporter\"})", "host")?;
    let load = by(api, "node_load1", "host")?;
    let cpus = by(
        api,
        "count by (host) (node_cpu_seconds_total{mode=\"idle\"})",
        "host",
    )?;
    let expression = "1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes";
    let used = by(api, expression, "host")?;
    let boot = by(api, "node_boot_time_seconds", "host")?;
    let row = |(host, up): (&String, &f64)| {
        let or_none = |text: Option<String>| text.unwrap_or_else(|| NONE.to_owned());
        let busy = load.get(host).zip(cpus.get(host));
        let days = boot.get(host).map(|boot| (now - boot) / 86400.0);
        vec![
            host.clone(),
            if *up == 0.0 {
                "응답 없음"
            } else {
                "응답"
            }
            .to_owned(),
            or_none(busy.map(|(load, cpus)| format!("{load:.1} / CPU {cpus:.0}개"))),
            or_none(used.get(host).copied().map(percent)),
            or_none(days.map(|days| format!("{days:.1}일"))),
        ]
    };
    let others = up.iter().filter(|(host, _)| !nodes.contains(host));
    let mut others: Vec<_> = others.collect();
    let site = Site::load();
    others.sort_by_cached_key(|(host, _)| site.host_key(host));
    Ok(others.into_iter().map(row).collect())
}

/// Each node Slurm knows GPUs of: the GPUs read, their heat and use, its links and its power.
pub(super) fn gpu_nodes(api: &Prometheus) -> Result<Vec<Vec<String>>, Error> {
    let host = |expression: &str| by(api, expression, "host");
    let expected = host("host:gpus_expected:max")?;
    let seen = host("count by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)")?;
    let low = host("min by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)")?;
    let high = host("max by (host) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)")?;
    let held = by(api, "max by (node) (slurm_node_gpus_alloc)", "node")?;
    let links = host("count by (host) (node_infiniband_state_id == 4)")?;
    let watts = host("max by (host) (host:wall_power_watts)")?;
    let hosts: BTreeSet<&String> = expected.keys().chain(seen.keys()).collect();
    let row = |host: &String| {
        let whole = |of: &BTreeMap<String, f64>| {
            of.get(host)
                .map_or_else(|| NONE.to_owned(), |count| format!("{count:.0}"))
        };
        let read = seen.get(host).copied().unwrap_or(0.0);
        let heat = low.get(host).zip(high.get(host));
        vec![
            host.clone(),
            match expected.get(host) {
                Some(expected) => format!("{read:.0} / {expected:.0}"),
                None => format!("{read:.0}"),
            },
            heat.map_or_else(
                || NONE.to_owned(),
                |(low, high)| format!("{low:.0}~{high:.0}°C"),
            ),
            whole(&held),
            whole(&links),
            watts.get(host).map_or_else(
                || NONE.to_owned(),
                |watts| format!("{} W", with_commas(*watts, 0)),
            ),
        ]
    };
    let mut hosts: Vec<&String> = hosts.into_iter().collect();
    let site = Site::load();
    hosts.sort_by_cached_key(|host| site.host_key(host));
    Ok(hosts.into_iter().map(row).collect())
}
