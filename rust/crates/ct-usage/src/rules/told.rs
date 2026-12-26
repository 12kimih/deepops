//! The rules measured by what their enforcers publish: new SSH sessions, the scratch space's and
//! the container images' cleanups; and the end of a membership.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::Path;

use ct_prom::Prometheus;
use ct_prom::api::{At, host_of, value};
use ct_prom::textfile::label_value;
use ct_sys::exits::Failure;
use ct_sys::time::{self, OtherDay};
use ct_term::measure::{files, size};
use ct_text::Json;
use ct_text::i18n::say;
use ct_text::json;
use ct_text::number::{general, truncate};
use jiff::ToSpan as _;
use jiff::civil::Date;

use super::{Asked, Part, Row, State, Unread, tells};
use crate::submit_holds;

const SSH: &str = "ssh-rate";
const SCRATCH: &str = "scratch-purge";
const CACHE: &str = "container-cache";
const MEMBERSHIP: &str = "membership-end";
const DAY: f64 = 86400.0;
/// A cleanup that has not run for so long is unknown.
const SILENT: f64 = 2.0 * DAY;
/// A membership that ends within so many days is a warning.
const SOON: i64 = 14;

/// The value of each host's series of an expression.
fn by_host(prometheus: &Prometheus, expression: &str) -> Result<BTreeMap<String, f64>, Unread> {
    let samples = prometheus.query(expression, At::Now)?;
    let one = |sample: &Json| {
        let host = host_of(sample.get("metric")).to_owned();
        value(sample)
            .map(|value| (host, value))
            .ok_or(Unread::Other)
    };
    samples.iter().map(one).collect()
}

/// A metric's series of the person alone.
fn of_person(asked: &Asked<'_>, metric: &str) -> String {
    format!("{metric}{{user=\"{}\"}}", label_value(asked.user))
}

/// The person's new SSH sessions on each login node against its limit, and a refusal now, by the
/// counts the enforcer decides by.
pub(super) fn ssh(asked: &Asked<'_>) -> Result<Row, Unread> {
    let language = asked.language;
    if asked.part("ssh").is_none() {
        return Ok(Row::off(language, SSH));
    }
    let prometheus = asked.prometheus.ok_or(Unread::NoPrometheus)?;
    let read = |metric: &str| by_host(prometheus, metric);
    let own = |metric: &str| by_host(prometheus, &of_person(asked, metric));
    let refuse = read("ssh_rate_refuse_sessions")?;
    if refuse.is_empty() {
        // No login node runs the limit.
        return Ok(Row::off(language, SSH));
    }
    let window = read("ssh_rate_window_seconds")?;
    let warn = read("ssh_rate_warn_sessions")?;
    let counts = own("ssh_rate_new_sessions")?;
    let until = own("ssh_rate_blocked_until_seconds")?;
    let repeats = own("ssh_rate_block_repeats")?;
    let at = |figures: &BTreeMap<String, f64>, host: &str| figures.get(host).copied();
    let count = |message: &str, n: i64| say(language, message).replace("{count}", &n.to_string());
    let mut hosts: Vec<(&String, i64)> = refuse
        .iter()
        .map(|(host, &n)| (host, truncate(n)))
        .collect();
    hosts.sort_by_cached_key(|(host, _)| asked.site.host_key(host));
    let part = |(host, cap): (&String, i64)| {
        let n = truncate(at(&counts, host).unwrap_or(0.0));
        let minutes = truncate((at(&window, host).unwrap_or(600.0) / 60.0).floor());
        let limit =
            count("{minutes}분에 {count}번", cap).replace("{minutes}", &minutes.to_string());
        let mine = count("{count}번", n);
        if let Some(until) = at(&until, host).filter(|&until| until > asked.now) {
            let local = |seconds: f64| time::local(truncate(seconds));
            let until = time::moment(local(until), local(asked.now), OtherDay::Date);
            let mut when = say(language, "{until}까지 새 접속 거부").replace("{until}", &until);
            // A repeat lasts longer than the block before it.
            if let Some(repeats) = at(&repeats, host).filter(|&repeats| repeats > 0.0) {
                when += &count(", 반복 차단 {count}번째", truncate(repeats) + 1);
            }
            return Part::new(host, mine, limit, State::Act).when(when);
        }
        let warned = at(&warn, host).unwrap_or(ct_text::number::float(cap));
        if ct_text::number::float(n) >= warned {
            let when = count("{count}번 도달 시 새 접속 거부", cap);
            return Part::new(host, mine, limit, State::Warn).when(when);
        }
        Part::new(host, mine, limit, State::Ok)
    };
    Ok(Row::places(
        language,
        SSH,
        hosts.into_iter().map(part).collect(),
    ))
}

/// Whether a cleanup is in effect, by when it last ran anywhere: false for never.
fn runs(asked: &Asked<'_>, prometheus: &Prometheus, metric: &str) -> Result<bool, Unread> {
    let last = by_host(prometheus, metric)?;
    let Some(last) = last.into_values().max_by(f64::total_cmp) else {
        return Ok(false);
    };
    if asked.now - last > SILENT {
        return Err(Unread::Silent);
    }
    Ok(true)
}

/// A figure of a rule as the settings have it; a rule without it cannot be told.
fn figure(rule: &Json, name: &str) -> Result<String, Unread> {
    match rule.get(name) {
        Json::Null => Err(Unread::Other),
        value => Ok(value.as_str().map_or_else(|| value.repr(), str::to_owned)),
    }
}

/// What of the person's the last run of the scratch space's purge listed to go, and when first:
/// the run's own figures of each person, for the list itself is in their own directory.
pub fn scratch(asked: &Asked<'_>) -> Result<Row, Unread> {
    let language = asked.language;
    let Some(rule) = asked.part("scratch") else {
        return Ok(Row::off(language, SCRATCH));
    };
    let prometheus = asked.prometheus.ok_or(Unread::NoPrometheus)?;
    let above = rule
        .get("above_fill")
        .as_float()
        .filter(|&fill| fill != 0.0);
    let above = above.map_or(String::new(), |fill| {
        say(language, "{root} 사용률 {percent:g}% 초과 시 ")
            .replace("{root}", rule.get("root").text())
            .replace("{percent:g}", &general(100.0 * fill, 6))
    });
    // Where nobody is told, a file goes its days of grace after it is listed.
    let step = if tells(asked.rules) {
        "알림"
    } else {
        "목록 등재"
    };
    let limit = say(
        language,
        "{stale}일 미사용 파일, {over}{step} {grace}일 뒤 정리",
    )
    .replace("{stale}", &figure(rule, "stale_days")?)
    .replace("{over}", &above)
    .replace("{step}", say(language, step))
    .replace("{grace}", &figure(rule, "grace_days")?);
    if !runs(
        asked,
        prometheus,
        "scratch_space_last_success_timestamp_seconds",
    )? {
        return Ok(Row::off(language, SCRATCH));
    }
    let own = |metric: &str| by_host(prometheus, &of_person(asked, metric));
    let total = |metric: &str| -> Result<f64, Unread> { Ok(own(metric)?.into_values().sum()) };
    let due = total("scratch_space_purge_due_files")?;
    if due == 0.0 {
        let listed = total("scratch_space_purge_listed_files")?;
        let bytes = total("scratch_space_purge_listed_bytes")?;
        let have = if listed == 0.0 {
            say(language, "정리 예정 파일 없음").to_owned()
        } else {
            say(language, "정리 예정 파일 없음 (미사용 {files} {size})")
                .replace("{files}", &files(listed, language))
                .replace("{size}", &size(bytes))
        };
        return Ok(Row::new(language, SCRATCH, have, limit, State::Ok));
    }
    let bytes = total("scratch_space_purge_due_bytes")?;
    let have = format!("{} {}", files(due, language), size(bytes));
    let first = own("scratch_space_purge_next_timestamp_seconds")?;
    let first = first
        .into_values()
        .min_by(f64::total_cmp)
        .unwrap_or(asked.now);
    let day = time::day(time::local(truncate(first)));
    let enforced = by_host(prometheus, "scratch_space_purge_enforced")?;
    if enforced.values().any(|&on| on == 0.0) {
        // A cleanup on report removes nothing: that is said, never a date.
        let report = say(language, ct_site::enforcement::REPORT_ONLY);
        let limit = format!("{limit}, {report}");
        let row = Row::new(language, SCRATCH, have, limit, State::Warn);
        return Ok(row.when(say(language, "삭제 없음")));
    }
    let when = say(language, "{day}부터 정리").replace("{day}", &day);
    let row = Row::new(language, SCRATCH, have, limit, State::Act);
    Ok(row.when(when).detail("first", day))
}

/// The cleanup of the container images on each node: its terms, while it runs. What it counts
/// is no person's.
pub(super) fn container_cache(asked: &Asked<'_>) -> Result<Row, Unread> {
    let language = asked.language;
    let Some(rule) = asked.part("container_cache") else {
        return Ok(Row::off(language, CACHE));
    };
    let prometheus = asked.prometheus.ok_or(Unread::NoPrometheus)?;
    if !runs(
        asked,
        prometheus,
        "container_storage_gc_last_success_timestamp_seconds",
    )? {
        return Ok(Row::off(language, CACHE));
    }
    let percent = rule
        .get("max_used_percent")
        .as_float()
        .ok_or(Unread::Other)?;
    let limit = say(
        language,
        "{days}일 미사용 시 삭제, 디스크 {percent:g}% 초과 시 오래된 것부터",
    )
    .replace("{days}", &figure(rule, "unused_days")?)
    .replace("{percent:g}", &general(percent, 6));
    Ok(Row::new(language, CACHE, "", limit, State::Ok))
}

/// The person's end as the roster has it; None where the site has none, or the person none.
enum End {
    Off,
    None,
    At(Json),
}

fn end_of(asked: &Asked<'_>) -> Result<End, Unread> {
    let directory = asked.rules.get("ends_dir").map_or("", Json::text);
    if directory.is_empty() {
        return Ok(End::Off);
    }
    // The person's own file, which only they can read.
    let path = Path::new(directory).join(asked.user);
    let text = match fs::read_to_string(&path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(End::None),
        text => text.map_err(|error| Failure::file(&path, error))?,
    };
    if ct_text::text::strip(&text).is_empty() {
        return Ok(End::None);
    }
    match json::parse(&text) {
        Ok(entry) if entry.truthy() => Ok(End::At(entry)),
        Ok(_) => Ok(End::None),
        Err(_) => Err(Unread::Other),
    }
}

/// The day of a date written whole: 2026-12-07.
fn day(text: &str) -> Option<Date> {
    let lengths: Vec<usize> = text.split('-').map(str::len).collect();
    (lengths == [4, 2, 2]).then(|| text.parse().ok()).flatten()
}

/// The end of the person's membership, as the submit holds apply it: from the day after it.
pub fn membership(asked: &Asked<'_>) -> Result<Row, Unread> {
    let language = asked.language;
    let entry = match end_of(asked)? {
        End::Off => return Ok(Row::off(language, MEMBERSHIP)),
        End::None => {
            let none = say(language, "종료일 없음");
            return Ok(Row::new(language, MEMBERSHIP, none, "", State::Ok));
        }
        End::At(entry) => entry,
    };
    let ends = entry.get("ends").as_str().ok_or(Unread::Other)?;
    let today = time::local(truncate(asked.now));
    let mine = say(language, "종료일 {day}").replace("{day}", ends);
    if submit_holds::has_ended(ends, &time::day(today)) {
        let stops = entry.get("login_expires").as_str().ok_or(Unread::Other)?;
        let when = say(language, "새 잡 제출 보류, {day}부터 로그인 차단").replace("{day}", stops);
        return Ok(Row::new(language, MEMBERSHIP, mine, "", State::Act).when(when));
    }
    let last = day(ends).ok_or(Unread::Other)?;
    let soon = today.date().saturating_add(SOON.days());
    let state = if last <= soon { State::Warn } else { State::Ok };
    let next = time::day(last.saturating_add(1.day()).at(0, 0, 0, 0));
    let when = say(language, "{day}부터 새 잡 제출 보류").replace("{day}", &next);
    Ok(Row::new(language, MEMBERSHIP, mine, "", state).when(when))
}
