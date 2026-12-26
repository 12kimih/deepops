//! What the ledger reads of a day: the runs from Slurm's accounting, and each minute's power,
//! GPU energy and GPU holders from Prometheus.

use std::collections::BTreeSet;
use std::time::Duration;

use ct_prom::Prometheus;
use ct_slurm::accounting::window;
use ct_slurm::hosts::hostnames;
use ct_slurm::jobs::accounting_label;
use ct_slurm::{Kind, Slurm};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::number::{float, parse_float, round};
use indexmap::IndexMap;

use crate::strict::{Entry, Wrong};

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
    pub number: i64,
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

/// A record of sacct's. What Slurm leaves out or empty is nothing or 0; what is of another kind is
/// refused, for a run read as less than it is would be billed so.
pub struct Record<'a>(Entry<'a>);

impl<'a> Record<'a> {
    pub fn new(record: &'a Json) -> Result<Self, Wrong> {
        let row = Entry::new(record, "a job of Slurm's accounting")?;
        let number = row.whole("job_id")?;
        Ok(Record(row.named(&number.to_string())))
    }

    pub fn number(&self) -> Result<i64, Wrong> {
        self.0.whole("job_id")
    }

    pub fn text(&self, key: &str) -> Result<String, Wrong> {
        self.0.text_or_none(key).map(str::to_owned)
    }

    fn part(&self, key: &str) -> Result<Option<Entry<'a>>, Wrong> {
        let given = self.0.given(key);
        given.map(|_| self.0.row(key)).transpose()
    }

    pub fn reservation(&self) -> Result<String, Wrong> {
        let part = self.part("reservation")?;
        let name = part.map_or(Ok(""), |part| part.text_or_none("name"))?;
        Ok(name.to_owned())
    }

    /// The allocated count of one kind of resource.
    pub fn allocated(&self, kind: &str, name: &str) -> Result<i64, Wrong> {
        let Some(part) = self.part("tres")? else {
            return Ok(0);
        };
        if part.given("allocated").is_none() {
            return Ok(0);
        }
        for item in part.rows("allocated")? {
            if item.text_or_none("type")? == kind && item.text_or_none("name")? == name {
                return Ok(item.whole_or_none("count")?.max(0));
            }
        }
        Ok(0)
    }

    pub fn elapsed(&self) -> Result<i64, Wrong> {
        let part = self.part("time")?;
        let elapsed = part.map_or(Ok(0), |time| time.whole_or_none("elapsed"))?;
        Ok(elapsed.max(0))
    }

    /// The start and the end of a run; None for one that never started. No end where it has none.
    pub fn times(&self) -> Result<Option<(i64, Option<i64>)>, Wrong> {
        let Some(time) = self.part("time")? else {
            return Ok(None);
        };
        let at = |key: &str| {
            let at = time.whole_or_none(key)?;
            Ok((!UNSET.contains(&at)).then_some(at))
        };
        let end = at("end")?;
        Ok(at("start")?.map(|start| (start, end)))
    }
}

/// The failure a reply of Slurm's is that nobody can read.
#[expect(clippy::needless_pass_by_value, reason = "it is given to map_err")]
pub fn unreadable(why: Wrong) -> Failure {
    Failure::NoAnswer(why.to_string())
}

fn run(record: &Json, until: i64) -> Result<Option<Run>, Wrong> {
    let read = Record::new(record)?;
    let Some((start, end)) = read.times()? else {
        return Ok(None);
    };
    Ok(Some(Run {
        job_id: accounting_label(record),
        number: read.number()?,
        time: Span {
            start,
            end: end.map_or(until, |end| end.min(until)),
        },
        open: end.is_none(),
        user: read.text("user")?,
        account: read.text("account")?,
        partition: read.text("partition")?,
        reservation: read.reservation()?,
        nodes: hostnames(&read.text("nodes")?),
        cpus: read.allocated("cpu", "")?,
        gpus: read.allocated("gres", "gpu")?,
    }))
}

/// Every run of every job within a span.
pub fn runs(slurm: &Slurm, span: Span) -> Result<Vec<Run>, Failure> {
    let reply = slurm.load_some(Kind::Usage, &window(span.start, span.end))?;
    let mut runs = Vec::new();
    for record in reply.into_records() {
        runs.extend(run(&record, span.end).map_err(unreadable)?);
    }
    Ok(runs)
}

/// The numbers of the jobs the controller has.
pub fn known_jobs(slurm: &Slurm) -> Result<BTreeSet<i64>, Failure> {
    let reply = slurm.load_some::<&str>(Kind::Jobs, &[])?;
    let number = |job: Json| Entry::new(&job, "a job of the controller's")?.whole("job_id");
    let numbers = reply.into_records().map(number);
    numbers.collect::<Result<_, _>>().map_err(unreadable)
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
            let read = match sample.items() {
                [at, value] => at.as_float().zip(value.as_str()),
                _ => None,
            };
            let Some((at, value)) = read else {
                let shown = sample.repr();
                let why = format!("Prometheus gave {shown} for a sample, no time and value");
                return Err(Failure::NoAnswer(why));
            };
            let minute = round((at - float(start)) / float(MINUTE)).saturating_sub(1);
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

/// The labels of the jobs that hold each GPU in each minute, by host and by GPU.
type Held = IndexMap<String, IndexMap<String, Vec<BTreeSet<String>>>>;

/// Each minute's readings of a day, by host and by GPU.
#[derive(Debug, Clone, Default)]
pub struct Power {
    /// The whole host, in watts.
    pub wall: IndexMap<String, Row>,
    /// Each GPU's energy within the minute, in joules.
    pub gpu: IndexMap<String, IndexMap<String, Row>>,
    pub held: Held,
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

/// What `read` makes of the series a range query by the minute gives. A day of every GPU is some
/// hundred thousand samples: they are read where they stand, and gone before the next query.
fn range<T>(
    api: &Prometheus,
    expression: &str,
    span: Span,
    read: impl FnOnce(&[Json]) -> Result<T, Failure>,
) -> Result<T, Failure> {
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
    read(reply.dig(&["data", "result"]).items())
}

/// The labels of the jobs that hold each GPU of each host, by the minute. A series at a time: there
/// is one of the whole day for each job, however short.
fn held(series: &[Json], day: Span) -> Result<Held, Failure> {
    let (mut out, count) = (Held::new(), day.minutes());
    for one in series {
        let rows = minutes_of(
            std::slice::from_ref(one),
            day.start,
            count,
            &["host", "gpu", "job_id"],
        )?;
        for (key, row) in rows {
            let [host, gpu, job] = key.as_slice() else {
                continue;
            };
            let gpus = out.entry(host.clone()).or_default();
            let slots = gpus
                .entry(gpu.clone())
                .or_insert_with(|| vec![BTreeSet::new(); count]);
            for (slot, held) in slots.iter_mut().zip(row) {
                if held.is_some_and(|held| held != 0.0) {
                    slot.insert(job.clone());
                }
            }
        }
    }
    Ok(out)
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
    let wall = range(&api, WALL, ends(whole), |series| {
        minutes_of(series, start, count, &["host"])
    })?;
    for (key, row) in wall {
        if let (Some(row), [host]) = (within(row, beyond, max_gap), key.as_slice()) {
            out.wall.insert(host.clone(), row);
        }
    }
    let by_gpu = ["host", "gpu"];
    let mut energy = range(&api, GPU_ENERGY, whole, |series| {
        counter_minutes(series, start, count, &by_gpu)
    })?;
    let power = range(&api, GPU_POWER, ends(whole), |series| {
        minutes_of(series, start, count, &by_gpu)
    })?;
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
    out.held = range(&api, GPU_HELD, ends(day), |series| held(series, day))?;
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

    #[test]
    fn a_record_of_another_kind_is_refused_and_an_empty_one_is_nothing() {
        const RUN: &str = r#"{"job_id": 7, "user": "alice", "account": "a", "partition": "gpu", "nodes": "g1", "reservation": {"name": ""},
            "time": {"start": 60, "end": 120, "elapsed": 60}, "tres": {"allocated": [{"type": "cpu", "name": "", "count": 4}]}}"#;
        let read = |text: &str| run(&ct_text::json::parse(text).unwrap(), 200);
        let billed = |text: &str| {
            let record = ct_text::json::parse(text).unwrap();
            Record::new(&record).and_then(|record| record.elapsed())
        };
        assert_eq!(read(RUN).unwrap().unwrap().cpus, 4);
        for (from, to, key) in [
            (r#""count": 4"#, r#""count": "4""#, "count"),
            (r#""count": 4"#, r#""count": 4.5"#, "count"),
            (
                r#""allocated": ["#,
                r#""other": 1, "allocated": [5, "#,
                "allocated[0]",
            ),
            (r#""start": 60"#, r#""start": "60""#, "start"),
            (r#""end": 120"#, r#""end": true"#, "end"),
            (r#""user": "alice""#, r#""user": 5"#, "user"),
            (r#""account": "a""#, r#""account": ["a"]"#, "account"),
            (r#""nodes": "g1""#, r#""nodes": ["g1"]"#, "nodes"),
            (r#""name": ""}"#, r#""name": 5}"#, "name"),
            (r#""job_id": 7"#, r#""job_id": "7""#, "job_id"),
        ] {
            let why = read(&RUN.replacen(from, to, 1))
                .map(drop)
                .unwrap_err()
                .to_string();
            assert!(
                why.starts_with("a job of Slurm's accounting") && why.contains(key),
                "{why}"
            );
        }
        let elapsed =
            |to: &str| billed(&RUN.replace(r#""elapsed": 60"#, &format!(r#""elapsed": {to}"#)));
        assert_eq!(
            (
                elapsed("60").unwrap(),
                elapsed("null").unwrap(),
                elapsed("-5").unwrap()
            ),
            (60, 0, 0)
        );
        assert!(
            elapsed(r#""60""#)
                .unwrap_err()
                .to_string()
                .contains("(7): time: elapsed is a text")
        );
        let empty = read(&RUN.replace(r#""tres": {"allocated""#, r#""tres": {"other""#))
            .unwrap()
            .unwrap();
        assert_eq!((empty.cpus, empty.gpus), (0, 0));
    }
}
