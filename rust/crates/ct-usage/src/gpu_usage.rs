//! `usage gpu`: what a job's GPUs did, running or finished, and how much of its CPUs it kept busy.
//!
//! Two sources, each row naming its own: Slurm's accounting, per job step, and Prometheus, per
//! GPU over the job's run. The exit status is the idle GPU rule's, for the person.

use std::process::ExitCode;

use ct_cli::{Command, Opt, run_main};
use ct_prom::api::{At, Error, Prometheus, value};
use ct_site::Site;
use ct_slurm::jobs::accounting_label;
use ct_slurm::order::SiteOrder;
use ct_slurm::read::{Error as SlurmError, Kind, Slurm, num, seconds};
use ct_slurm::tres::{Stat, listed, step_usage};
use ct_sys::exits::{CANNOT_RUN, Failure, Judges};
use ct_sys::output;
use ct_term::grid::{Column, Grid};
use ct_term::measure::{Clock, duration};
use ct_term::palette::Role;
use ct_term::theme::{Theme, piece};
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number::{float, parse_int, truncate};
use ct_text::text::{all_digits, natural, strip};
use indexmap::IndexMap;

use crate::idle;
use crate::io_report::{fixed, percent};
use crate::usage::{Context, JSON_NOTE, Lines, Shown, table};

const NAME: &str = "usage gpu";
const SOURCES: &[&str] = &["auto", "slurm", "prometheus"];
/// The shortest window that holds a sample, where the site's facts do not say the interval.
const DEFAULT_STEP: i64 = 60;

const SOURCES_NOTE: &str = "\
Sources (each row names its own):
  slurm       sacct's TRESUsageInAve and TRESUsageInMax for gres/gpuutil and gres/gpumem, per
              job step: each task's high-water mark, averaged and maxed over the tasks.
              Present only where Slurm gathers GPU usage (AutoDetect=nvml in gres.conf).
  prometheus  DCGM, per GPU in Slurm's numbering: the mean and the max over the job's run,
              with SM activity (how much of the GPU the kernels kept busy: utilisation only
              says a kernel ran) and board power, which Slurm does not record.
              Kept as long as Prometheus keeps data; a job shorter than one sample may have none.
--source auto (the default) prefers Slurm's figures and falls back to Prometheus'.";
const CPU_NOTE: &str = "\
CPU: the job's CPU time (sacct TotalCPU) over its allocated CPUs times its elapsed
time, as seff computes it: what share of its CPUs it kept busy. Slurm adds a step's
CPU time when the step ends, so a running job's share counts its finished steps.";

pub fn command() -> Command {
    let source = "auto (default: Slurm's figures where the job has them, else Prometheus'), slurm or prometheus";
    let options = vec![
        Opt::positional(
            "job",
            "JOB",
            false,
            "the job: an id, or ARRAY_TASK for an array task (default: yours holding GPUs now)",
        )
        .brief(),
        Opt::user("NAME", "someone else's jobs instead of yours"),
        Opt::valued(&["--source"], "WHERE", source)
            .choices(SOURCES)
            .brief(),
        Opt::json(
            "one object, schema 1 (below): jobs, one report each; skipped, jobs not in the accounting yet",
        ),
    ];
    Command {
        usage: "usage gpu [OPTIONS] [JOB]".to_owned(),
        machine: Some("--json"),
        notes: vec![SOURCES_NOTE.into(), CPU_NOTE.into(), JSON_NOTE.into()],
        summary_ko: "실행 중이거나 종료된 잡의 GPU 사용률, SM 활동, 메모리, 전력".into(),
        judges: Judges::Risk,
        ..Command::new(
            NAME,
            "what a job's GPUs did: utilisation, SM activity, memory and power, running or finished",
            options,
        )
    }
}

/// What a figure is written in.
#[derive(Debug, Clone, Copy)]
enum Unit {
    Percent,
    Gib,
    Watts,
}

/// A figure of a GPU, as its key, its column and its series have it.
struct Figure {
    key: &'static str,
    header: &'static str,
    series: &'static str,
    /// How Prometheus sums it over the run.
    over: &'static str,
    unit: Unit,
}

const fn figure(
    key: &'static str,
    header: &'static str,
    series: &'static str,
    over: &'static str,
    unit: Unit,
) -> Figure {
    Figure {
        key,
        header,
        series,
        over,
        unit,
    }
}

const MEAN: &str = "avg_over_time";
const MAX: &str = "max_over_time";
const UTIL: &str = "job_device:dcgm_gpu_util_ratio:max";
const SM: &str = "job_device:dcgm_sm_util_ratio:max";
const MEMORY: &str = "job_device:dcgm_fb_used_bytes:max";
const POWER: &str = "job_device:dcgm_power_watts:max";
/// Utilisation says a kernel ran; SM activity how much of the GPU it kept busy; memory and board
/// power what it held and drew.
const FIGURES: [Figure; 8] = [
    figure("util_mean", "UTIL MEAN", UTIL, MEAN, Unit::Percent),
    figure("util_max", "UTIL MAX", UTIL, MAX, Unit::Percent),
    figure("sm_mean", "SM MEAN", SM, MEAN, Unit::Percent),
    figure("sm_max", "SM MAX", SM, MAX, Unit::Percent),
    figure("memory_mean_bytes", "MEM MEAN", MEMORY, MEAN, Unit::Gib),
    figure("memory_max_bytes", "MEM MAX", MEMORY, MAX, Unit::Gib),
    figure("power_mean_watts", "POWER MEAN", POWER, MEAN, Unit::Watts),
    figure("power_max_watts", "POWER MAX", POWER, MAX, Unit::Watts),
];

impl Unit {
    fn text(self, figure: &Json) -> String {
        let Some(figure) = figure.as_float() else {
            return "-".to_owned();
        };
        match self {
            Unit::Percent => percent(figure),
            Unit::Gib => format!("{}G", fixed(figure / 1_073_741_824.0, 1)),
            Unit::Watts => format!("{}W", fixed(figure, 0)),
        }
    }
}

/// The figures of one GPU or one step; null for one its source does not have.
struct Measured {
    source: &'static str,
    place: String,
    figures: Map,
}

impl Measured {
    fn new(source: &'static str, place: String) -> Self {
        let none = FIGURES.iter().map(|figure| (figure.key, Json::Null));
        Measured {
            source,
            place,
            figures: none.collect(),
        }
    }

    fn to_json(&self) -> Json {
        let mut fields = Map::new();
        fields.insert("source", self.source.into());
        fields.insert("where", self.place.as_str().into());
        for (key, figure) in &self.figures {
            fields.insert(key, figure.clone());
        }
        Json::Map(fields)
    }
}

/// A systemd span in seconds or minutes ("60s", "2min", "90"), in seconds.
fn span_seconds(span: &str) -> Option<i64> {
    let span = strip(span);
    let digits = span.find(|c: char| !c.is_numeric()).unwrap_or(span.len());
    let (number, unit) = span.split_at(digits);
    let number = parse_int(number).filter(|_| all_digits(number))?;
    match strip(unit) {
        "" | "s" | "sec" => Some(number),
        "m" | "min" => number.checked_mul(60),
        _ => None,
    }
}

fn step(site: &Site) -> i64 {
    let span = site.get("gpu_allocation_interval").text();
    span_seconds(span).unwrap_or(DEFAULT_STEP)
}

/// The jobs of a report: what is asked of them, by what, and when.
struct Reader<'r> {
    source: &'r str,
    prometheus: Option<&'r Prometheus>,
    /// The shortest window that holds a sample.
    step: i64,
    now: f64,
    site: &'r Site,
}

/// The figures of one job, its rows and what is missing of them.
struct Report {
    fields: Map,
    rows: Vec<Measured>,
    notes: Vec<String>,
    cpus: i64,
    cpu_seconds: f64,
    elapsed: i64,
}

fn whole(value: &Json) -> i64 {
    value.as_int().unwrap_or(0)
}

fn holds_gpus(job: &Json) -> bool {
    let held = listed(job.dig(&["tres", "allocated"]));
    held.keys()
        .any(|key| key == "gres/gpu" || key.starts_with("gres/gpu:"))
}

/// The start and the end of a job's run, now while it runs; None for one that never started.
fn run_of(job: &Json, now: f64) -> Option<(f64, f64)> {
    let time = |name| whole(job.dig(&["time", name]));
    let (start, end) = (time("start"), time("end"));
    let ended = end != 0 && end >= start;
    (start != 0).then(|| (float(start), if ended { float(end) } else { now }))
}

/// A row for each step that has Slurm's GPU figures.
fn slurm_rows(job: &Json) -> Vec<Measured> {
    let row = |step: &Json| {
        let (peak, mean) = (step_usage(step, Stat::Max), step_usage(step, Stat::Average));
        if !peak.contains_key("gres/gpuutil") && !peak.contains_key("gres/gpumem") {
            return None;
        }
        let ratio = |of: &IndexMap<String, Json>| {
            let percent = of.get("gres/gpuutil").and_then(Json::as_float);
            Json::from(percent.map(|percent| percent / 100.0))
        };
        let memory =
            |of: &IndexMap<String, Json>| of.get("gres/gpumem").cloned().unwrap_or_default();
        let place = step.dig(&["step", "id"]).text().to_owned();
        let mut row = Measured::new("slurm", place);
        for (key, figure) in [
            ("util_mean", ratio(&mean)),
            ("util_max", ratio(&peak)),
            ("memory_mean_bytes", memory(&mean)),
            ("memory_max_bytes", memory(&peak)),
        ] {
            row.figures.insert(key, figure);
        }
        Some(row)
    };
    job.get("steps").items().iter().filter_map(row).collect()
}

impl Reader<'_> {
    /// A row for each GPU the job held, over its run.
    fn prometheus_rows(
        &self,
        prometheus: &Prometheus,
        label: &str,
        (start, end): (f64, f64),
    ) -> Result<Vec<Measured>, Error> {
        let span = truncate(end - start).max(self.step);
        let mut found: IndexMap<String, Measured> = IndexMap::new();
        for figure in &FIGURES {
            let (over, series) = (figure.over, figure.series);
            let expression =
                format!("max by (host, device) ({over}({series}{{job_id=\"{label}\"}}[{span}s]))");
            for sample in prometheus.query(&expression, At::Time(end))? {
                let named = |name: &str| {
                    let label = sample.get("metric").find(name).map(Json::text);
                    label.unwrap_or("?").to_owned()
                };
                let place = format!("{}/{}", named("host"), named("device"));
                let row = found
                    .entry(place.clone())
                    .or_insert_with(|| Measured::new("prometheus", place));
                row.figures.insert(figure.key, value(&sample).into());
            }
        }
        found.sort_by_cached_key(|place, _| {
            let (host, device) = place.split_once('/').unwrap_or((place, ""));
            (self.site.host_key(host), natural(device))
        });
        Ok(found.into_values().collect())
    }

    fn report(&self, job: &Json) -> Report {
        let label = accounting_label(job);
        let held = listed(job.dig(&["tres", "allocated"]));
        let count = |name: &str| {
            held.get(name)
                .cloned()
                .filter(Json::truthy)
                .unwrap_or(0.into())
        };
        let (cpus, elapsed) = (whole(&count("cpu")), whole(job.dig(&["time", "elapsed"])));
        let cpu_seconds = seconds(job.dig(&["time", "total"]));
        let measured = cpus != 0 && elapsed != 0;
        let share = measured.then(|| cpu_seconds / float(cpus * elapsed));
        let states: Vec<&str> = job
            .dig(&["state", "current"])
            .items()
            .iter()
            .map(Json::text)
            .collect();
        let mut fields = Map::new();
        for (key, value) in [
            ("job", label.as_str().into()),
            ("cluster", job.get("cluster").clone()),
            ("user", job.get("user").clone()),
            ("account", job.get("account").clone()),
            ("partition", job.get("partition").clone()),
            ("state", states.join("/").into()),
            ("nodes", job.get("nodes").clone()),
            ("gpus", count("gres/gpu")),
            ("elapsed", elapsed.into()),
            ("cpus", cpus.into()),
            ("cpu_seconds", cpu_seconds.into()),
            ("cpu_efficiency", share.into()),
        ] {
            fields.insert(key, value);
        }
        let (mut rows, mut notes) = (Vec::new(), Vec::new());
        if self.source != "prometheus" {
            rows = slurm_rows(job);
            if rows.is_empty() {
                notes.push(
                    "Slurm recorded no GPU usage (it gathers it only with AutoDetect=nvml)"
                        .to_owned(),
                );
            }
        }
        if self.source == "prometheus" || (self.source == "auto" && rows.is_empty()) {
            match (run_of(job, self.now), self.prometheus) {
                (None, _) => notes.push("the job has not started".to_owned()),
                (_, None) => {
                    notes.push(format!("no prometheus_url in {}", ct_site::facts::path()));
                }
                (Some(run), Some(prometheus)) => {
                    match self.prometheus_rows(prometheus, &label, run) {
                        Err(why) => notes.push(why.to_string()),
                        Ok(found) if found.is_empty() => notes.push(
                            "Prometheus has no samples of it (older than its retention, shorter than one sample, or from before the per-job rules were deployed)"
                                .to_owned(),
                        ),
                        Ok(found) => rows.extend(found),
                    }
                }
            }
        }
        Report {
            fields,
            rows,
            notes,
            cpus,
            cpu_seconds,
            elapsed,
        }
    }
}

impl Report {
    fn to_json(&self) -> Json {
        let mut fields = self.fields.clone();
        let rows = self.rows.iter().map(Measured::to_json).collect();
        fields.insert("rows", Json::List(rows));
        let notes = self.notes.iter().map(|note| note.as_str().into()).collect();
        fields.insert("notes", Json::List(notes));
        Json::Map(fields)
    }

    fn cpu_line(&self) -> String {
        let (cpus, share) = (
            self.cpus,
            self.fields.get("cpu_efficiency").unwrap_or(&Json::Null),
        );
        if share.as_float().is_none() {
            return format!("CPU: {cpus} allocated, no run time to measure against");
        }
        let busy = self.cpu_seconds / float(self.elapsed);
        let share = Unit::Percent.text(share);
        let state = self.fields.get("state").map_or("", Json::text);
        // Slurm adds a step's CPU time when it ends: a running step is not counted yet.
        let running = state.split('/').any(|state| state == "RUNNING");
        let only = if running { ", finished steps only" } else { "" };
        format!("CPU: {busy:.1} of {cpus} busy on average ({share}){only}")
    }

    fn render(&self, theme: &Theme) -> String {
        let text = |name| self.fields.get(name).map_or("", Json::text);
        let gpus = self.fields.get("gpus").map_or(0, whole);
        let several = if gpus == 1 { "" } else { "s" };
        let elapsed = duration(self.elapsed, Clock::Short);
        let tally = [
            piece(format!("{} / {}", text("user"), text("account")), Role::Sub),
            piece(text("state"), Role::Sub),
            piece(
                format!("{elapsed} on {}, {gpus} GPU{several}", text("nodes")),
                Role::Sub,
            ),
        ];
        let title = format!("Job {} on {}", text("job"), text("cluster"));
        let mut lines = Vec::new();
        if self.rows.is_empty() {
            lines.push(theme.section(&title, theme.cols, &tally));
        } else {
            let mut columns = vec![Column::left("GPU / STEP").wrapping()];
            columns.extend(FIGURES.iter().map(|figure| Column::right(figure.header)));
            columns.push(Column::left("SOURCE").wrapping());
            let mut grid = Grid::new(theme, columns);
            for row in &self.rows {
                let mut cells = vec![vec![piece(&row.place, Role::Text)]];
                cells.extend(FIGURES.iter().map(|figure| {
                    let value = row.figures.get(figure.key).unwrap_or(&Json::Null);
                    vec![piece(figure.unit.text(value), Role::Text)]
                }));
                cells.push(vec![piece(row.source, Role::Muted)]);
                grid.row(cells);
            }
            lines.push(grid.render(&title, &tally));
        }
        lines.push(theme.note(&[piece(self.cpu_line(), Role::Sub)], 2, 2));
        let notes = self.notes.iter();
        lines.extend(notes.map(|note| theme.note(&[piece(note, Role::Muted)], 2, 2)));
        lines.join("\n")
    }
}

/// The records of the jobs asked for, in one call of sacct, and those no record answers for. One
/// among several answers by its label, its own id or its array's; what sacct gives for a single
/// id is all that job's.
fn accounting(slurm: &Slurm, ids: &[String]) -> Result<(Vec<Json>, Vec<String>), SlurmError> {
    if ids.is_empty() {
        return Ok((Vec::new(), Vec::new()));
    }
    let jobs: Vec<Json> = slurm
        .load_some(Kind::Accounting, &[ids.join(",")])?
        .into_records()
        .collect();
    let answers = |id: &String| {
        if ids.len() == 1 {
            return !jobs.is_empty();
        }
        jobs.iter().any(|job| {
            let array = num(job.dig(&["array", "job_id"])).filter(|&array| array != 0);
            accounting_label(job) == *id
                || job.get("job_id").repr() == *id
                || array.is_some_and(|array| array.to_string() == *id)
        })
    };
    let missing = ids.iter().filter(|id| !answers(id)).cloned().collect();
    Ok((jobs, missing))
}

fn show(words: Vec<String>) -> Result<u8, Failure> {
    let site = Site::load();
    let (args, theme) = command().parse(&site, words)?;
    let context = Context::of(site, args.text("user"), None)?;
    let asked = context.asked();
    let job = args.text("job").filter(|job| !job.is_empty());
    let ids = if let Some(job) = job {
        vec![job.to_owned()]
    } else {
        let listed = context.slurm.load(Kind::JobsDetail)?;
        let (mut mine, _) = idle::jobs(listed.records(), asked.now, &SiteOrder::of(asked.site));
        mine.retain(|job| job.user == context.user && !job.gpus.is_empty());
        mine.into_iter().map(|job| job.label).collect()
    };
    let (jobs, missing) = accounting(&context.slurm, &ids)?;
    let refused = |why: String| {
        output::say(&format!("{NAME}: {why}"));
        Ok(CANNOT_RUN)
    };
    if let Some(job) = job.filter(|_| !missing.is_empty()) {
        return refused(format!("no job {job} in Slurm's accounting"));
    }
    let held: Vec<&Json> = jobs.iter().filter(|job| holds_gpus(job)).collect();
    if let Some(job) = job.filter(|_| held.is_empty()) {
        return refused(format!("job {job} holds no GPUs"));
    }
    let reader = Reader {
        source: args.text("source").unwrap_or("auto"),
        prometheus: context.prometheus.as_ref(),
        step: step(&context.site),
        now: asked.now,
        site: &context.site,
    };
    let reports: Vec<Report> = held.into_iter().map(|job| reader.report(job)).collect();
    let rows = [idle::measure(&asked, None)?];
    let mut figures = Map::new();
    figures.insert(
        "jobs",
        Json::List(reports.iter().map(Report::to_json).collect()),
    );
    // One running now that the accounting has not recorded yet is said and skipped.
    let skipped = missing.iter().map(|job| job.as_str().into()).collect();
    figures.insert("skipped", Json::List(skipped));
    let shown = Shown {
        command: NAME,
        user: &context.user,
        rows: &rows,
        figures,
    };
    shown.emit(args.on("json"), || {
        let title = format!("Idle GPUs of {}", context.user);
        let mut text = table(&rows, &theme, &title, Lines::Every);
        if !reports.is_empty() {
            let reports: Vec<String> = reports.iter().map(|report| report.render(&theme)).collect();
            text += &(reports.join("\n") + "\n");
        }
        for job in &missing {
            let said = format!("job {job} is not in Slurm's accounting yet; skipped");
            text += &(theme.note(&[piece(said, Role::Muted)], 2, 2) + "\n");
        }
        text
    })
}

pub fn main(words: Vec<String>) -> ExitCode {
    run_main(NAME, || show(words))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_span_past_every_count_is_none() {
        assert_eq!(span_seconds(" 2min "), Some(120));
        assert_eq!(span_seconds("9223372036854775807min"), None);
    }
}
