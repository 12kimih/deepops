//! What the ledger reads of a day: the runs from Slurm's accounting, and each minute's power,
//! GPU energy and GPU holders from Prometheus.

use std::collections::BTreeSet;
use std::time::Duration;

use ct_prom::Prometheus;
use ct_slurm::accounting::window;
use ct_slurm::hosts::hostnames;
use ct_slurm::jobs::accounting_label;
use ct_slurm::{Error, Kind, Slurm};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::number::{float, parse_float, round};
use indexmap::IndexMap;

pub const MINUTE: i64 = 60;
/// How long Prometheus may take for an answer.
const ANSWER: Duration = Duration::from_secs(30);
/// Slurm's words for a time it does not know (a run that never started, one without an end):
/// `NO_VAL` and `INFINITE`, or none.
const UNSET: [i64; 3] = [0, 0xFFFF_FFFE, 0xFFFF_FFFF];

const WALL: &str = "avg_over_time(host:wall_power_watts[1m])";
const GPU_ENERGY: &str = "max by (host, gpu) (DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL)";
const GPU_POWER: &str = "max by (host, gpu) (avg_over_time(DCGM_FI_DEV_BOARD_POWER_WATTS[1m]))";
const GPU_HELD: &str = "count by (host, gpu, job_id) (max by (host, device, job_id) \
     (host_device:slurm_gpu_allocated:max) * on (host, device) group_left (gpu) \
     host_gpu:dcgm_slurm_device:info)";

/// A span of Unix times, its end not in it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Span {
    pub start: i64,
    pub end: i64,
}

impl Span {
    pub fn minutes(self) -> usize {
        usize::try_from((self.end - self.start).div_euclid(MINUTE)).unwrap_or(0)
    }

    /// How many seconds two spans have in common.
    pub fn overlap(self, other: Span) -> i64 {
        (self.end.min(other.end) - self.start.max(other.start)).max(0)
    }
}

/// One run of a job: one requeued or preempted has a run for each time it held its resources.
#[derive(Debug, Clone)]
pub struct Run {
    /// Its label (`100_5`), by which Prometheus knows it too.
    pub job_id: String,
    /// Slurm's own number, by which the controller has it.
    pub number: Option<i64>,
    /// To the end of what is read for a run still going.
    pub time: Span,
    /// Whether accounting has no end for it.
    pub open: bool,
    pub user: String,
    pub account: String,
    pub partition: String,
    pub reservation: String,
    pub nodes: Vec<String>,
    pub cpus: i64,
    pub gpus: i64,
}

/// The allocated count of one kind of resource in a record of sacct's.
pub fn allocated(record: &Json, kind: &str, name: &str) -> i64 {
    let mut items = record.dig(&["tres", "allocated"]).items().iter();
    let found =
        items.find(|item| item.get("type").text() == kind && item.get("name").text() == name);
    found.map_or(0, |item| item.get("count").as_int().unwrap_or(0).max(0))
}

/// The start and the end of a run in a record of sacct's; None for one that never started. No
/// end where it has none.
pub fn times(record: &Json) -> Option<(i64, Option<i64>)> {
    let at = |key: &str| record.dig(&["time", key]).as_int().unwrap_or(0);
    let known = |time: i64| (!UNSET.contains(&time)).then_some(time);
    Some((known(at("start"))?, known(at("end"))))
}

fn run(record: &Json, until: i64) -> Option<Run> {
    let (start, end) = times(record)?;
    let text = |key: &str| record.get(key).text().to_owned();
    Some(Run {
        job_id: accounting_label(record),
        number: record.get("job_id").as_int(),
        time: Span {
            start,
            end: end.map_or(until, |end| end.min(until)),
        },
        open: end.is_none(),
        user: text("user"),
        account: text("account"),
        partition: text("partition"),
        reservation: record.dig(&["reservation", "name"]).text().to_owned(),
        nodes: hostnames(record.get("nodes").text()),
        cpus: allocated(record, "cpu", ""),
        gpus: allocated(record, "gres", "gpu"),
    })
}

/// Every run of every job within a span.
pub fn runs(slurm: &Slurm, span: Span) -> Result<Vec<Run>, Error> {
    let reply = slurm.load_some(Kind::Usage, &window(span.start, span.end))?;
    let runs = reply
        .into_records()
        .filter_map(|record| run(&record, span.end));
    Ok(runs.collect())
}

/// The numbers of the jobs the controller has.
pub fn known_jobs(slurm: &Slurm) -> Result<BTreeSet<i64>, Error> {
    let reply = slurm.load_some::<&str>(Kind::Jobs, &[])?;
    let numbers = reply
        .into_records()
        .filter_map(|job| job.get("job_id").as_int());
    Ok(numbers.collect())
}

/// The value of each minute; None where there is none.
pub type Row = Vec<Option<f64>>;
/// Rows by the values of the labels asked for.
type Rows = IndexMap<Vec<String>, Row>;

/// The rows of a range query whose samples stand at the end of each minute; of two samples of
/// one minute the larger.
fn minutes_of(series: &[Json], start: i64, count: usize, by: &[&str]) -> Result<Rows, Failure> {
    let mut out = Rows::new();
    for one in series {
        let key = by
            .iter()
            .map(|label| one.dig(&["metric", label]).text().to_owned());
        let row = out
            .entry(key.collect())
            .or_insert_with(|| vec![None; count]);
        for sample in one.get("values").items() {
            let [at, value] = sample.items() else {
                continue;
            };
            let (at, value) = (at.as_float().unwrap_or(0.0), value.text());
            let minute = round((at - float(start)) / float(MINUTE)) - 1;
            let Some(place) = usize::try_from(minute).ok().and_then(|i| row.get_mut(i)) else {
                continue;
            };
            if matches!(value, "NaN" | "+Inf" | "-Inf") {
                continue;
            }
            let value = parse_float(value).ok_or_else(|| {
                let shown = ct_text::text::repr(value);
                Failure::NoAnswer(format!("could not convert string to float: {shown}"))
            })?;
            *place = Some(place.map_or(value, |there| if value > there { value } else { there }));
        }
    }
    Ok(out)
}

/// The increase of a counter within each minute, read at the minutes' edges; None where an edge
/// is missing or the counter went back (a driver begun again).
fn counter_minutes(
    series: &[Json],
    start: i64,
    count: usize,
    by: &[&str],
) -> Result<Rows, Failure> {
    let edges = minutes_of(series, start - MINUTE, count + 1, by)?;
    let increase = |pair: &[Option<f64>]| match pair {
        [Some(a), Some(b)] if b >= a => Some(b - a),
        _ => None,
    };
    let rows = edges
        .into_iter()
        .map(|(key, row)| (key, row.windows(2).map(increase).collect()));
    Ok(rows.collect())
}

/// Fills each gap of so many minutes or fewer that has a value on both sides, on a line between
/// the two; how many minutes are still missing.
pub fn fill_gaps(row: &mut [Option<f64>], max_gap: usize) -> i64 {
    let (mut missing, mut last) = (0, None::<(usize, f64)>);
    let mut gap = 0_usize;
    for at in 0..=row.len() {
        let now = row.get(at).copied().flatten();
        if now.is_none() && at < row.len() {
            gap += 1;
            continue;
        }
        if gap > 0 {
            match (last, now) {
                (Some((before, from)), Some(to)) if gap <= max_gap => {
                    let steps = count_of(gap + 1);
                    for (step, place) in row.iter_mut().skip(before + 1).take(gap).enumerate() {
                        *place = Some(from + (to - from) * count_of(step + 1) / steps);
                    }
                }
                _ => missing += i64::try_from(gap).unwrap_or(i64::MAX),
            }
        }
        gap = 0;
        last = now.map(|value| (at, value));
    }
    missing
}

fn count_of(number: usize) -> f64 {
    float(i64::try_from(number).unwrap_or(i64::MAX))
}

/// Each minute's readings of a day, by host and by GPU.
#[derive(Debug, Clone, Default)]
pub struct Power {
    /// The whole host, in watts.
    pub wall: IndexMap<String, Row>,
    /// Each GPU's energy within the minute, in joules.
    pub gpu: IndexMap<String, IndexMap<String, Row>>,
    /// The labels of the jobs that hold each GPU.
    pub held: IndexMap<String, IndexMap<String, Vec<BTreeSet<String>>>>,
}

/// The minutes of a row without those beyond the day at each end, its short gaps filled: one at
/// an end has its neighbour among those. None where the day itself has no sample.
fn within(mut row: Row, beyond: usize, max_gap: usize) -> Option<Row> {
    let day = beyond..row.len().saturating_sub(beyond);
    if row.get(day.clone())?.iter().all(Option::is_none) {
        return None;
    }
    fill_gaps(&mut row, max_gap);
    row.get(day).map(<[_]>::to_vec)
}

fn range(api: &Prometheus, expression: &str, span: Span) -> Result<Vec<Json>, Failure> {
    let reply = api.read(
        "/api/v1/query_range",
        &[
            ("query", expression),
            ("start", &span.start.to_string()),
            ("end", &span.end.to_string()),
            ("step", &MINUTE.to_string()),
        ],
    );
    let reply = reply.map_err(|error| Failure::NoAnswer(error.to_string()))?;
    if reply.get("status").text() != "success" {
        return Err(Failure::NoAnswer(format!(
            "Prometheus range query failed: {expression}"
        )));
    }
    Ok(reply.dig(&["data", "result"]).items().to_vec())
}

/// The readings of a day. Those of a few minutes beyond each end are read too, for the gaps
/// there of so many minutes or fewer.
pub fn power(url: &str, day: Span, max_gap: usize) -> Result<Power, Failure> {
    let api = Prometheus::new(url, ANSWER, "");
    let beyond = if max_gap > 0 { max_gap + 1 } else { 0 };
    let margin = i64::try_from(beyond).unwrap_or(0) * MINUTE;
    let whole = Span {
        start: day.start - margin,
        end: day.end + margin,
    };
    // A sample stands at the end of its minute; a counter is read at the start of the first too.
    let ends = |span: Span| Span {
        start: span.start + MINUTE,
        ..span
    };
    let (start, count) = (whole.start, whole.minutes());
    let mut out = Power::default();
    for (key, row) in minutes_of(&range(&api, WALL, ends(whole))?, start, count, &["host"])? {
        if let (Some(row), [host]) = (within(row, beyond, max_gap), key.as_slice()) {
            out.wall.insert(host.clone(), row);
        }
    }
    let by_gpu = ["host", "gpu"];
    let mut energy = counter_minutes(&range(&api, GPU_ENERGY, whole)?, start, count, &by_gpu)?;
    let power = minutes_of(&range(&api, GPU_POWER, ends(whole))?, start, count, &by_gpu)?;
    for (key, watts) in power {
        let row = energy.entry(key).or_insert_with(|| vec![None; count]);
        for (joules, watts) in row.iter_mut().zip(watts) {
            *joules = joules.or_else(|| watts.map(|watts| watts * float(MINUTE)));
        }
    }
    for (key, row) in energy {
        if let (Some(row), [host, gpu]) = (within(row, beyond, max_gap), key.as_slice()) {
            let gpus = out.gpu.entry(host.clone()).or_default();
            gpus.insert(gpu.clone(), row);
        }
    }
    let count = day.minutes();
    let holders = range(&api, GPU_HELD, ends(day))?;
    for (key, row) in minutes_of(&holders, day.start, count, &["host", "gpu", "job_id"])? {
        let [host, gpu, job] = key.as_slice() else {
            continue;
        };
        let gpus = out.held.entry(host.clone()).or_default();
        let slots = gpus
            .entry(gpu.clone())
            .or_insert_with(|| vec![BTreeSet::new(); count]);
        for (slot, held) in slots.iter_mut().zip(row) {
            if held.is_some_and(|held| held != 0.0) {
                slot.insert(job.clone());
            }
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_short_gap_is_filled_between_its_neighbours_a_long_one_is_not() {
        let some = Some;
        let mut row = vec![
            some(1.0),
            None,
            None,
            some(4.0),
            None,
            None,
            None,
            some(8.0),
        ];
        assert_eq!(fill_gaps(&mut row, 2), 3);
        let filled = vec![
            some(1.0),
            some(2.0),
            some(3.0),
            some(4.0),
            None,
            None,
            None,
            some(8.0),
        ];
        assert_eq!(row, filled);
        let mut row = vec![None, some(1.0), None];
        assert_eq!(fill_gaps(&mut row, 2), 2, "one at an end has one neighbour");
        assert_eq!(fill_gaps(&mut [], 2), 0);
        assert_eq!(fill_gaps(&mut [None, None], 5), 2);
    }

    #[test]
    fn a_gap_at_midnight_has_its_neighbour_beyond_it() {
        let row = vec![Some(3.0), None, Some(1.0), Some(1.0), None, Some(5.0)];
        assert_eq!(within(row, 2, 1), Some(vec![Some(1.0), Some(1.0)]));
        let row = vec![Some(1.0), None, None, Some(4.0)];
        assert_eq!(within(row, 1, 2), None, "nothing of the day itself");
    }
}
