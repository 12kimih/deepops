//! What each GPU is doing now, from the monitoring stack, keyed by Slurm's index.
//!
//! Slurm says which job holds a GPU; only the GPU says whether it works, and only the host sees
//! a process that runs on it outside any job. The figures are a scrape old at most, the
//! processes a minute.

use std::thread;
use std::time::Duration;

use ct_text::Json;
use ct_text::json::object;
use ct_text::text::all_digits;
use indexmap::IndexMap;

use crate::api::{At, Error, Prometheus, value};
use crate::tables::{LIVE_TIMEOUT, OUTSIDE, SERIES};

/// A process on a GPU in no Slurm job.
#[derive(Debug, Clone, PartialEq)]
pub struct Process {
    pub user: String,
    pub name: String,
    pub bytes: f64,
}

/// The figures of one GPU; None for one Prometheus has no series for.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Figures {
    /// The share of the time it works, 0 to 1.
    pub busy: Option<f64>,
    /// Bytes in use.
    pub memory: Option<f64>,
    /// Bytes it has.
    pub capacity: Option<f64>,
    /// Watts.
    pub power: Option<f64>,
    /// Degrees Celsius.
    pub temperature: Option<f64>,
    /// The temperature at which its clocks slow down.
    pub slowdown: Option<f64>,
    /// The largest first.
    pub outside: Vec<Process>,
}

/// A GPU by its host and Slurm's index.
pub type Gpus = IndexMap<(String, i64), Figures>;

impl Figures {
    fn figure(&mut self, name: &str) -> Option<&mut Option<f64>> {
        Some(match name {
            "busy" => &mut self.busy,
            "memory" => &mut self.memory,
            "capacity" => &mut self.capacity,
            "power" => &mut self.power,
            "temperature" => &mut self.temperature,
            "slowdown" => &mut self.slowdown,
            _ => return None,
        })
    }

    pub fn to_json(&self) -> Json {
        let process = |p: &Process| {
            object([
                ("user", p.user.as_str().into()),
                ("process", p.name.as_str().into()),
                ("bytes", p.bytes.into()),
            ])
        };
        object([
            ("busy", self.busy.into()),
            ("memory", self.memory.into()),
            ("capacity", self.capacity.into()),
            ("power", self.power.into()),
            ("temperature", self.temperature.into()),
            ("slowdown", self.slowdown.into()),
            (
                "outside",
                Json::List(self.outside.iter().map(process).collect()),
            ),
        ])
    }
}

/// The host and index of a series keyed as Slurm numbers GPUs (device="nvidia3").
fn key(metric: &Json) -> Option<(String, i64)> {
    let index = metric
        .get("device")
        .text()
        .strip_prefix("nvidia")
        .filter(|index| all_digits(index))?;
    Some((
        metric.find("host")?.as_str()?.to_owned(),
        ct_text::number::parse_int(index)?,
    ))
}

/// The figures from the results of each query and those of the processes outside.
pub fn merge(results: &[(&str, Vec<Json>)], outside: &[Json]) -> Gpus {
    let mut gpus = Gpus::new();
    for (name, samples) in results {
        for sample in samples {
            if let (Some(key), Some(value)) = (key(sample.get("metric")), value(sample))
                && let Some(figure) = gpus.entry(key).or_default().figure(name)
            {
                *figure = Some(value);
            }
        }
    }
    for sample in outside {
        let metric = sample.get("metric");
        if let (Some(key), Some(bytes)) = (key(metric), value(sample)) {
            let process = Process {
                user: metric.get("user").text().to_owned(),
                name: metric.get("process").text().to_owned(),
                bytes,
            };
            gpus.entry(key).or_default().outside.push(process);
        }
    }
    for figures in gpus.values_mut() {
        figures.outside.sort_by(|a, b| {
            b.bytes
                .total_cmp(&a.bytes)
                .then_with(|| (&a.user, &a.name).cmp(&(&b.user, &b.name)))
        });
    }
    gpus
}

/// What each GPU a Prometheus watches is doing now. The wait is short: a view that redraws
/// every few seconds has no longer for its figures. So its queries go out at once, and where
/// several fail the first of them says why.
pub fn read(url: &str) -> Result<Gpus, Error> {
    let api = &Prometheus::new(url, Duration::from_secs(LIVE_TIMEOUT), "");
    let ask = |query| api.query(query, At::Now);
    thread::scope(|asking| {
        let series: Vec<_> = SERIES
            .iter()
            .map(|&(name, query)| (name, asking.spawn(move || ask(query))))
            .collect();
        let outside = ask(OUTSIDE);
        let mut results = Vec::with_capacity(series.len());
        for (name, answer) in series {
            results.push((name, joined(answer)?));
        }
        Ok(merge(&results, &outside?))
    })
}

/// What a thread gives; one that panicked ends the program by itself.
fn joined<T>(thread: thread::ScopedJoinHandle<'_, T>) -> T {
    thread
        .join()
        .unwrap_or_else(|panicked| std::panic::resume_unwind(panicked))
}
