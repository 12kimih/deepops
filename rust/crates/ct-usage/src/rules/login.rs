//! A person on this login node against its limits: their user slice's memory, tasks and CPU, and
//! the quota of the node's own disk.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use ct_slurm::sizes::form;
use ct_sys::exits::Failure;
use ct_sys::signals;
use ct_term::measure::size;
use ct_text::Json;
use ct_text::i18n::say;
use ct_text::json::Map;
use ct_text::number::{float, general, grouped, parse_float, parse_int};
use ct_text::text::{all_digits, lines, strip, words};
use nix::sys::resource::{UsageWho, getrusage};
use nix::sys::time::TimeValLike as _;

use super::{Asked, Part, Row, State, near};
use crate::disk_report::amounts_text;
use crate::user_quota;

const RULE: &str = "login-limits";
const CGROUPS: &str = "/sys/fs/cgroup";
/// The directories one quota holds on a login node's own disk.
const TMP: [&str; 2] = ["/tmp", "/var/tmp"];
/// How long the CPU is measured over.
const SAMPLE: Duration = Duration::from_secs(1);

/// The user slice of an account.
fn slice(uid: u32) -> PathBuf {
    Path::new(CGROUPS).join(format!("user.slice/user-{uid}.slice"))
}

/// A file's text; None where there is no such file. One that may not be read is unknown, never
/// none.
fn read(path: &Path) -> Result<Option<String>, Failure> {
    match fs::read_to_string(path) {
        Ok(text) => Ok(Some(strip(&text).to_owned())),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(Failure::file(path, error)),
    }
}

/// A figure of the slice that is no number.
fn no_number(path: &Path) -> Failure {
    Failure::NoAnswer(format!("{}: not a number", path.display()))
}

/// The CPU time a slice has used, in seconds.
fn slice_cpu(slice: &Path) -> Result<f64, Failure> {
    let text = read(&slice.join("cpu.stat"))?.unwrap_or_default();
    let used = lines(&text)
        .into_iter()
        .find_map(|line| line.strip_prefix("usage_usec "))
        .and_then(parse_int);
    Ok(float(used.unwrap_or(0)) / 1e6)
}

/// The CPU time this process and those it waited for have used, in seconds.
fn own_cpu() -> f64 {
    let used = |who| {
        getrusage(who).map_or(0, |usage| {
            usage.user_time().num_microseconds() + usage.system_time().num_microseconds()
        })
    };
    float(used(UsageWho::RUSAGE_SELF) + used(UsageWho::RUSAGE_CHILDREN)) / 1e6
}

/// The start of a measure of a person's CPU. Taken first, so that a run's other reads go on
/// while it runs and only its rest is waited for.
pub struct Sample {
    slice: f64,
    own: f64,
    began: Instant,
}

impl Sample {
    pub fn begin(uid: u32) -> Result<Self, Failure> {
        Ok(Sample {
            slice: slice_cpu(&slice(uid))?,
            own: own_cpu(),
            began: Instant::now(),
        })
    }

    /// The CPUs the slice used since, less what this process did meanwhile: its own work is in
    /// the slice too.
    fn end(self, slice: &Path) -> Result<f64, Failure> {
        let rest = SAMPLE.saturating_sub(self.began.elapsed());
        if !rest.is_zero() {
            signals::sleep(rest)?;
        }
        let elapsed = self.began.elapsed().max(SAMPLE).as_secs_f64();
        let used = slice_cpu(slice)? - self.slice - (own_cpu() - self.own);
        Ok(used.max(0.0) / elapsed)
    }
}

/// Where an amount stands against its limit, and what the limit does once reached.
fn level(asked: &Asked<'_>, used: i64, limit: i64, reached: &str) -> (State, String) {
    let language = asked.language;
    if used >= limit {
        let what = say(language, reached);
        let when = say(language, "한도 도달: {what}").replace("{what}", what);
        return (State::Act, when);
    }
    if float(used) >= near(asked.rules) * float(limit) {
        return (State::Warn, say(language, "한도 근접").to_owned());
    }
    (State::Ok, String::new())
}

/// A count of the slice against its most; None without a limit.
fn counted(
    asked: &Asked<'_>,
    slice: &Path,
    [controller, name, reached]: [&str; 3],
    figure: impl Fn(i64) -> String,
) -> Result<Option<Part>, Failure> {
    let number = |file: &str| -> Result<Option<i64>, Failure> {
        let path = slice.join(format!("{controller}.{file}"));
        let text = read(&path)?;
        match text.as_deref() {
            None | Some("" | "max") => Ok(None),
            Some(text) => parse_int(text).map(Some).ok_or_else(|| no_number(&path)),
        }
    };
    let (Some(used), Some(most)) = (number("current")?, number("max")?) else {
        return Ok(None);
    };
    let (state, when) = level(asked, used, most, reached);
    let part = Part::new(say(asked.language, name), figure(used), figure(most), state);
    Ok(Some(part.when(when)))
}

/// The CPUs the slice uses against its quota; None without one. At it a person is slowed down
/// and nothing more, so it is never past a warning.
fn cpus(asked: &Asked<'_>, slice: &Path, start: Option<Sample>) -> Result<Option<Part>, Failure> {
    let path = slice.join("cpu.max");
    let text = read(&path)?.unwrap_or_default();
    let limit = words(&text);
    let (quota, period) = match limit.as_slice() {
        [] | ["max", ..] => return Ok(None),
        [quota, period, ..] => (parse_int(quota), parse_int(period)),
        [_] => (None, None),
    };
    let (Some(quota), Some(period)) = (quota, period.filter(|&period| period != 0)) else {
        return Err(no_number(&path));
    };
    let quota = float(quota) / float(period);
    let start = match start {
        Some(start) => start,
        None => Sample::begin(asked.uid)?,
    };
    let used = start.end(slice)?;
    let (state, when) = if used >= near(asked.rules) * quota {
        (State::Warn, say(asked.language, "한도 근접: 속도 저하"))
    } else {
        (State::Ok, "")
    };
    let part = Part::new("CPU", format!("{used:.1}"), general(quota, 6), state);
    Ok(Some(part.when(when)))
}

/// What the person holds on the node's own disk against its limit; None where there is none.
/// Another person's only they and root may read.
fn tmp(asked: &Asked<'_>) -> Option<Part> {
    let limit = asked.part("login_tmp")?;
    let language = asked.language;
    let name = TMP.join(", ");
    let number = |key: &str| limit.get(key).as_float().unwrap_or(0.0);
    let own = match user_quota::held(Path::new(TMP[0]), asked.uid) {
        Err(error) if error.kind() == io::ErrorKind::PermissionDenied => {
            let limit = amounts_text(number("bytes"), number("files"), language);
            let mine = say(language, "본인만 확인 가능");
            return Some(Part::new(name, mine, limit, State::Elsewhere));
        }
        own => own.ok()?,
    };
    let levels = [(own.bytes, own.hard_bytes), (own.files, own.hard_files)];
    let levels = levels.into_iter().filter(|&(_, hard)| hard != 0);
    let (state, when) = levels
        .map(|(used, hard)| level(asked, used, hard, "쓰기 거부"))
        .min_by_key(|&(state, _)| state)?;
    let part = Part::new(
        name,
        amounts_text(float(own.bytes), float(own.files), language),
        amounts_text(float(own.hard_bytes), float(own.hard_files), language),
        state,
    );
    Some(part.when(when))
}

/// The person on this host against each of its limits per person: memory and tasks now, the CPU
/// from the start of a sample (now without one), and what they hold in /tmp.
pub fn login(asked: &Asked<'_>, start: Option<Sample>) -> Result<Row, Failure> {
    let language = asked.language;
    if asked.part("login").is_none() {
        return Ok(Row::off(language, RULE));
    }
    let held = tmp(asked);
    let slice = slice(asked.uid);
    let mut parts = Vec::new();
    if slice.is_dir() {
        let bytes = |n| size(float(n));
        let memory = ["memory", "메모리", "초과한 프로세스 종료"];
        let tasks = ["pids", "프로세스", "새 프로세스 거부"];
        parts.extend(counted(asked, &slice, memory, bytes)?);
        parts.extend(counted(asked, &slice, tasks, |n| {
            super::pieces(language, n)
        })?);
        parts.extend(cpus(asked, &slice, start)?);
    }
    parts.extend(held);
    if parts.is_empty() {
        let none = say(language, "이 노드에 세션 없음");
        return Ok(Row::new(
            language,
            RULE,
            none,
            login_limits(asked),
            State::Ok,
        ));
    }
    Ok(Row::places(language, RULE, parts))
}

/// The limits, measured only on the hosts they hold on: where to look, and no state.
pub(super) fn elsewhere(asked: &Asked<'_>, place: &str) -> Row {
    let limits = login_limits(asked);
    Row::new(asked.language, RULE, "", limits, State::Elsewhere).detail("where", place)
}

/// The limits of a `[Slice]` section a person is told, as systemd reads them.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
struct SliceLimits {
    memory: Option<i64>,
    memory_high: Option<i64>,
    tasks: Option<i64>,
    cpus: Option<f64>,
}

impl SliceLimits {
    fn of(limits: &Map) -> Self {
        let text = |key: &str| match limits.get(key) {
            None => String::new(),
            Some(Json::Str(text)) => strip(text).to_owned(),
            Some(other) => other.repr(),
        };
        let bytes = |key: &str| {
            let read = form("systemd")?.parse(&text(key)).ok()?;
            (read != 0).then_some(read)
        };
        let share = text("CPUQuota");
        let share = share.strip_suffix('%').filter(|share| {
            let (whole, part) = share.split_once('.').unwrap_or((share, "0"));
            all_digits(whole) && all_digits(part)
        });
        let tasks = text("TasksMax");
        SliceLimits {
            memory: bytes("MemoryMax"),
            memory_high: bytes("MemoryHigh"),
            tasks: all_digits(&tasks).then(|| parse_int(&tasks)).flatten(),
            cpus: share.and_then(parse_float).map(|share| share / 100.0),
        }
    }
}

/// The person's limits on a login node, their role's or everyone's, as people are told them.
/// What else a slice has (its share of the I/O) stays untold.
fn login_limits(asked: &Asked<'_>) -> String {
    let language = asked.language;
    let of_people = asked.rules.get("login_people");
    let own = of_people
        .map(|people| people.get(asked.user))
        .filter(|own| own.truthy());
    let limits = own.or(asked.rules.get("login")).and_then(Json::as_map);
    let limits = limits.map(SliceLimits::of).unwrap_or_default();
    let sized = |message: &str, n: i64| say(language, message).replace("{size}", &size(float(n)));
    let mut said = Vec::new();
    said.extend(limits.memory.map(|n| sized("메모리 {size}", n)));
    said.extend(
        limits
            .memory_high
            .map(|n| sized("메모리 (속도 저하) {size}", n)),
    );
    let tasks = |n| say(language, "프로세스 {n:,}개").replace("{n:,}", &grouped(n));
    said.extend(limits.tasks.map(tasks));
    let cpus = |n| say(language, "CPU {n:g}개").replace("{n:g}", &general(n, 6));
    said.extend(limits.cpus.map(cpus));
    if let Some(tmp) = asked.part("login_tmp") {
        let number = |key: &str| tmp.get(key).as_float().unwrap_or(0.0);
        let amounts = amounts_text(number("bytes"), number("files"), language);
        said.push(format!("{} {amounts}", TMP.join(", ")));
    }
    said.join(", ")
}
