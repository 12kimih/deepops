//! The idle GPU rule: which running jobs leave the GPUs they hold unused.
//!
//! A job judged idle for the rule's hours is cancelled, so what is not known counts for the
//! job: a GPU nobody measured, one whose health nobody knew and one with a fault in the window
//! are never idle, and the time a job was suspended is not its own.

use std::collections::{HashMap, HashSet};

use ct_prom::api::{At, Error, Prometheus, host_of, value};
use ct_site::facts::{Place, Site};
use ct_slurm::gres;
use ct_slurm::jobs::{label, waiting};
use ct_slurm::order::{JobPlace, SiteOrder};
use ct_slurm::read::{Kind, Reply, num};
use ct_slurm::states::JobState;
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::number::{float, general, parse_int, truncate};
use ct_text::text::all_digits;
use indexmap::IndexMap;

use crate::rules::{Asked, Row, State, Unread};

/// The part of the window's minutes a GPU must have been measured in to be judged.
const SEEN: f64 = 0.9;

/// A GPU by its node and its place in slurmd's list there.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct Gpu {
    pub host: String,
    pub index: i64,
}

/// A job that holds an allocation.
#[derive(Debug, Clone, Default)]
pub struct Job {
    pub id: String,
    /// The id a person knows it by: an array task's has its array's.
    pub label: String,
    pub user: String,
    /// Whether it computes now: a suspended one holds its GPUs and is not to use them.
    pub running: bool,
    pub partition: String,
    pub qos: String,
    /// Which run of its number this is: when it started, None where Slurm does not say, and when
    /// it was last suspended or resumed, 0 for never.
    pub start: Option<i64>,
    pub resumed: i64,
    /// Seconds since it started.
    pub runtime: f64,
    /// Seconds it has been able to compute without a break: since its start, or since it was
    /// last resumed.
    pub awake: f64,
    pub gpus: Vec<Gpu>,
    /// The types of its GPUs, "" for a type Slurm does not name.
    pub gpu_type: String,
    /// Where lists of jobs have it; None where Slurm's record of it is not at hand.
    pub place: Option<JobPlace<Place>>,
}

/// What a person's jobs wait for.
#[derive(Debug, Clone, Default)]
pub struct Waiting {
    pub jobs: i64,
    pub gpus: i64,
    pub reasons: IndexMap<String, i64>,
    /// Seconds since the first of them was submitted.
    pub wait: f64,
}

/// The jobs that hold an allocation and, by person, those that wait, of Slurm's detailed list.
pub fn jobs(
    records: &[Json],
    now: f64,
    order: &SiteOrder,
) -> (Vec<Job>, IndexMap<String, Waiting>) {
    let mut holding = Vec::new();
    let mut queued: IndexMap<String, Waiting> = IndexMap::new();
    for job in records {
        let text = |field| job.get(field).text().to_owned();
        let known = |field| num(job.get(field)).filter(|&time| time != 0);
        let time = |field| known(field).map(float);
        let flags = job.get("job_state");
        if JobState::of(flags).holds() {
            let held = gres::of_job(job);
            let mut types: Vec<&str> = held.iter().map(|gpu| gpu.kind.as_str()).collect();
            types.retain(|kind| !kind.is_empty());
            types.sort_by_key(|kind| order.gpu_type(kind));
            types.dedup();
            let gpu_type = types.join(",");
            let start = time("start_time").unwrap_or(now);
            // When it was last suspended or resumed; 0 for a job that never was.
            let resumed = time("suspend_time").unwrap_or(0.0);
            let gpu = |gpu: gres::Held| Gpu {
                host: gpu.host,
                index: gpu.index,
            };
            holding.push(Job {
                place: Some(order.record(job)),
                id: job.get("job_id").repr(),
                label: label(job),
                user: text("user_name"),
                running: flags.items().iter().any(|flag| flag.text() == "RUNNING"),
                partition: text("partition"),
                qos: text("qos"),
                start: known("start_time"),
                resumed: known("suspend_time").unwrap_or(0),
                runtime: (now - start).max(0.0),
                awake: (now - start.max(resumed)).max(0.0),
                gpus: held.into_iter().map(gpu).collect(),
                gpu_type,
            });
        } else if let Some((tasks, gpus)) = waiting(job) {
            let entry = queued.entry(text("user_name")).or_default();
            entry.jobs += tasks;
            entry.gpus += gpus;
            let reason = Some(text("state_reason")).filter(|reason| !reason.is_empty());
            let reason = reason.unwrap_or_else(|| "None".to_owned());
            *entry.reasons.entry(reason).or_default() += tasks;
            if let Some(submitted) = time("submit_time") {
                entry.wait = entry.wait.max(now - submitted);
            }
        }
    }
    (holding, queued)
}

/// A figure of each GPU that has one.
pub type Figures = HashMap<Gpu, f64>;

/// A measure of each GPU, by Slurm's number for it.
///
/// That is its place in slurmd's list, which need not be the number the exporter labels it with:
/// by the wrong one a busy job could be judged by another's idle GPU. So each measure goes
/// through the one mapping, `host_gpu:dcgm_slurm_device:info`, which holds a host only where all
/// the numbers agree; a GPU it lacks has no figure.
fn per_gpu(prometheus: &Prometheus, measure: &str) -> Result<Figures, Error> {
    let expression = format!(
        "max by (host, gpu) ({measure}) * on (host, gpu) group_left (device) host_gpu:dcgm_slurm_device:info"
    );
    let figure = |sample: &Json| {
        let labels = sample.get("metric");
        let index = labels.get("device").text().strip_prefix("nvidia")?;
        let index = parse_int(index).filter(|_| all_digits(index))?;
        let host = host_of(labels).to_owned();
        Some((Gpu { host, index }, value(sample)?))
    };
    let samples = prometheus.query(&expression, At::Now)?;
    Ok(samples.iter().filter_map(figure).collect())
}

/// What makes a job idle: any of its GPUs at or under so many percent for so many seconds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rule {
    pub window: i64,
    pub threshold: f64,
}

/// The samples, one a minute, a GPU needs in so many seconds to be judged by them.
fn enough(seconds: i64) -> f64 {
    SEEN * float(seconds.div_euclid(60).max(1))
}

/// What was measured of the GPUs.
#[derive(Debug, Clone, Default)]
pub struct Measured {
    /// The highest use of each in the window, in percent: of those alone that may be judged.
    pub highest: Figures,
    /// The mean use of each lately, in percent.
    pub recent: Figures,
    pub memory_gib: Figures,
}

impl Measured {
    pub fn collect(prometheus: &Prometheus, window: i64) -> Result<Self, Error> {
        let get = |measure: &str| per_gpu(prometheus, measure);
        // The highest of whatever samples there are would let the last minutes after an
        // exporter's outage stand for the whole window.
        let minutes = get(&format!(
            "count_over_time((max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO))[{window}s:1m])"
        ))?;
        let mut highest = get(&format!(
            "100 * max_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[{window}s])"
        ))?;
        // Known healthy as long as it must be measured: after a change of the rules an alert
        // on a fault starts its wait anew, and the GPU reads as healthy meanwhile.
        let healthy = get(&format!(
            "count_over_time((host_gpu:fault:bool == 0)[{window}s:1m])"
        ))?;
        let faulty = get(&format!("max_over_time(host_gpu:fault:bool[{window}s])"))?;
        let recent = get("100 * avg_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[10m])")?;
        let known =
            |figures: &Figures, gpu: &Gpu| figures.get(gpu).is_some_and(|n| *n >= enough(window));
        highest.retain(|gpu, _| {
            known(&minutes, gpu)
                && known(&healthy, gpu)
                && faulty.get(gpu).is_some_and(|fault| *fault == 0.0)
                // An exporter silent at the window's end hides a job that has begun to use it.
                && recent.contains_key(gpu)
        });
        Ok(Measured {
            highest,
            recent,
            memory_gib: get("DCGM_FI_DEV_FB_USED_BYTES / 2^30")?,
        })
    }
}

/// What the rule finds of a job.
#[derive(Debug, Clone, Default)]
pub struct Found {
    /// The mean use of its GPUs lately, in percent; None where none has a figure.
    pub recent: Option<f64>,
    pub memory_gib: Option<f64>,
    /// How many of its GPUs report their memory.
    pub memory_known: i64,
    /// Its GPUs that stayed at or under the threshold through the window.
    pub idle_on: Vec<Gpu>,
    /// The highest use any of those reached in the window.
    pub highest: Option<f64>,
    pub idle: bool,
}

/// The sum of a job's figures and how many there are.
fn total(gpus: &[Gpu], of: &Figures) -> (f64, i64) {
    let figures = gpus.iter().filter_map(|gpu| of.get(gpu));
    figures.fold((0.0, 0), |(total, n), figure| (total + figure, n + 1))
}

/// Judges a job: idle once it has computed through the whole window without a break while any
/// GPU it holds stayed unused, whatever its others do. One nobody uses is kept from everyone.
pub fn judge(job: &Job, measured: &Measured, rule: Rule, site: &Site) -> Found {
    let mut unused: Vec<(&Gpu, f64)> = Vec::new();
    for gpu in &job.gpus {
        let highest = measured.highest.get(gpu).copied();
        if let Some(highest) = highest.filter(|highest| *highest <= rule.threshold)
            && !unused.iter().any(|(known, _)| *known == gpu)
        {
            unused.push((gpu, highest));
        }
    }
    unused.sort_by_key(|(gpu, _)| (site.host_key(&gpu.host), gpu.index));
    let highest = unused.iter().map(|&(_, highest)| highest);
    let (recent, measured_now) = total(&job.gpus, &measured.recent);
    let (memory, memory_known) = total(&job.gpus, &measured.memory_gib);
    Found {
        recent: (measured_now > 0).then(|| recent / float(measured_now)),
        memory_gib: (memory_known > 0).then_some(memory),
        memory_known,
        highest: highest.reduce(|top, one| if one > top { one } else { top }),
        idle: job.running && job.awake >= float(rule.window) && !unused.is_empty(),
        idle_on: unused.into_iter().map(|(gpu, _)| gpu.clone()).collect(),
    }
}

/// How far back [`idle_for`] looks: the hour between two runs past the window.
pub fn reach(hours: f64) -> i64 {
    truncate(hours * 3600.0) + 3600
}

/// For how many seconds the longest idle GPU of each of the jobs has been so, by the job's id:
/// since its last minute over the threshold, or since the job could compute. No further back than the
/// window where the figures before it are missing: nobody knows what the GPU did then.
pub fn idle_for(
    jobs: &[(&Job, &Found)],
    prometheus: &Prometheus,
    rule: Rule,
    reach: i64,
) -> Result<IndexMap<String, i64>, Error> {
    if jobs.is_empty() || reach <= rule.window {
        let jobs = jobs.iter();
        return Ok(jobs.map(|(job, _)| (job.id.clone(), rule.window)).collect());
    }
    let used = "max by (host, gpu) (DCGM_FI_DEV_GPU_UTIL_RATIO)";
    let minutes = per_gpu(
        prometheus,
        &format!("count_over_time(({used})[{reach}s:1m])"),
    )?;
    let over = general(rule.threshold / 100.0, 6);
    let busy = per_gpu(
        prometheus,
        &format!("time() - max_over_time(timestamp({used} > {over})[{reach}s:1m])"),
    )?;
    let since = |job: &Job, gpu: &Gpu| {
        if minutes.get(gpu).is_none_or(|n| *n < enough(reach)) {
            return rule.window;
        }
        let quiet = busy.get(gpu).copied().unwrap_or(float(reach));
        let quiet = if job.awake < quiet { job.awake } else { quiet };
        // A last use of no number is none known: it lengthens nothing.
        if quiet > float(rule.window) {
            truncate(quiet)
        } else {
            rule.window
        }
    };
    let longest = |(job, found): &(&Job, &Found)| {
        let each = found.idle_on.iter().map(|gpu| since(job, gpu));
        (job.id.clone(), each.max().unwrap_or(rule.window))
    };
    Ok(jobs.iter().map(longest).collect())
}

/// The ids of the jobs that leave their GPUs idle on the cluster of a Prometheus, from its
/// series alone: what a site's message says of a cluster whose Slurm this host does not ask.
pub fn idle_now(prometheus: &Prometheus, rule: Rule, site: &Site) -> Result<Vec<String>, Error> {
    let allocated =
        prometheus.query("max by (job_id, node, gpu) (slurm_gpu_allocated)", At::Now)?;
    let mut held: IndexMap<String, Vec<Gpu>> = IndexMap::new();
    for sample in &allocated {
        let labels = sample.get("metric");
        if let Some(index) = parse_int(labels.get("gpu").text()) {
            let host = labels.get("node").text().to_owned();
            let job = held.entry(labels.get("job_id").text().to_owned());
            job.or_default().push(Gpu { host, index });
        }
    }
    let before = format!(
        "max by (job_id) (slurm_gpu_allocated offset {}s)",
        rule.window
    );
    let before = prometheus.query(&before, At::Now)?;
    let ids = before
        .iter()
        .map(|sample| sample.dig(&["metric", "job_id"]));
    let before: HashSet<&str> = ids.map(Json::text).collect();
    held.retain(|id, _| before.contains(id.as_str()));
    if held.is_empty() {
        return Ok(Vec::new());
    }
    let measured = Measured::collect(prometheus, rule.window)?;
    let through = float(rule.window);
    let jobs = held.into_iter().map(|(id, gpus)| Job {
        id,
        gpus,
        running: true,
        runtime: through,
        awake: through,
        ..Job::default()
    });
    let mut idle: Vec<String> = jobs
        .filter(|job| judge(job, &measured, rule, site).idle)
        .map(|job| job.id)
        .collect();
    idle.sort();
    Ok(idle)
}

/// The threshold as a phrase: nothing is below 0%, else "5% 이하".
pub fn at_most(threshold: f64, language: Language) -> String {
    if threshold == 0.0 {
        return "0%".to_owned();
    }
    let percent = format!("{}%", general(threshold, 6));
    say(language, "{percent} 이하").replace("{percent}", &percent)
}

/// What makes a job idle, as the hourly record and `usage` say it.
pub fn words(hours: f64, threshold: f64, language: Language) -> String {
    let message = "할당된 GPU 중 하나라도 사용률이 {hours:g}시간 넘게 {util} (이상 감지 GPU 제외)";
    say(language, message)
        .replace("{hours:g}", &general(hours, 6))
        .replace("{util}", &at_most(threshold, language))
}

const RULE: &str = "gpu-idle";

/// The person's running GPU jobs that the hourly run would call idle, and whether the cancel
/// takes them; from the jobs a caller has read already, or read here.
pub fn measure(asked: &Asked<'_>, listed: Option<&Reply>) -> Result<Row, Unread> {
    let language = asked.language;
    let Some(rule) = asked.part("gpu_idle") else {
        return Ok(Row::off(language, RULE));
    };
    let Some(prometheus) = asked.prometheus else {
        let why = Unread::NoPrometheus.why();
        return Ok(Row::unknown(language, RULE, why));
    };
    let figure = |name| rule.get(name).as_float().unwrap_or(0.0);
    let (hours, threshold) = (figure("idle_hours"), figure("idle_util_threshold"));
    let judged_by = Rule {
        window: truncate(hours * 3600.0),
        threshold,
    };
    // A config from before the rule had modes gives the hours of a cancel instead.
    let cancel = match rule.get("cancel").text() {
        "" if rule.get("cancel_after_hours").truthy() => "enforce",
        "" => "off",
        cancel => cancel,
    };
    let own;
    let listed = if let Some(listed) = listed {
        listed
    } else {
        own = asked.slurm.load(Kind::JobsDetail)?;
        &own
    };
    let order = SiteOrder::of(asked.site);
    let (mut mine, _) = jobs(listed.records(), asked.now, &order);
    mine.retain(|job| job.user == asked.user && !job.gpus.is_empty());
    let limit = words(hours, threshold, language);
    if mine.is_empty() {
        let none = say(language, "GPU 잡 없음");
        return Ok(Row::new(language, RULE, none, limit, State::Ok));
    }
    let measured = Measured::collect(prometheus, judged_by.window)?;
    let idle = mine
        .iter()
        .filter(|job| judge(job, &measured, judged_by, asked.site).idle);
    let idle: Vec<&Job> = idle.collect();
    let text = say(language, "GPU 잡 {jobs}개 중 유휴 {idle}개")
        .replace("{jobs}", &mine.len().to_string())
        .replace("{idle}", &idle.len().to_string());
    if idle.is_empty() {
        return Ok(Row::new(language, RULE, text, limit, State::Ok));
    }
    let labels: Vec<&str> = idle.iter().map(|job| job.label.as_str()).collect();
    let labels = labels.join(", ");
    let (state, when) = match cancel {
        "enforce" => {
            let message = "GPU 유휴 {hours:g}시간에 자동 취소 ({ids})";
            let when = say(language, message).replace("{hours:g}", &general(hours, 6));
            (State::Act, when.replace("{ids}", &labels))
        }
        // A cancel not in force is said as that; without one, the jobs alone.
        "report" => {
            let reported = say(language, ct_site::enforcement::REPORT_ONLY);
            (State::Warn, format!("{reported} ({labels})"))
        }
        _ => (State::Warn, labels),
    };
    let ids = idle.iter().map(|job| job.id.as_str().into()).collect();
    let row = Row::new(language, RULE, text, limit, state).when(when);
    Ok(row.detail("jobs", Json::List(ids)))
}
