//! The scratch space's cleanup: each person's files listed for removal, told once for each date.

use std::collections::BTreeMap;

use ct_prom::api::{At, Error, Prometheus};
use ct_prom::textfile::{Series, render};
use ct_sys::time::{day, local};
use ct_term::measure::{count, files, size};
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::number::truncate;
use indexmap::IndexMap;

use super::{DAY, Told, part_lines, series};

/// How long a notice's key is kept once its date is no longer listed: past any grace, so a date
/// listed again is never told twice.
pub const PURGE_FORGET: f64 = 90.0 * DAY;
/// How far apart someone is told again whose list grew: a file goes only once a notice reached
/// its owner while it was listed.
pub const PURGE_AGAIN: f64 = 7.0 * DAY;
/// When each person's latest notice first reached them, for the cleanup to read.
pub const PURGE_TOLD: &str = "slurm_usage_report_purge_told_timestamp_seconds";
/// 1 for whom one has reached no one yet.
pub const PURGE_MISSED: &str = "slurm_usage_report_purge_undelivered";

/// Someone on a scratch space: its host and their login.
pub type Person = (String, String);

/// The files of a person listed for removal.
#[derive(Debug, Clone, PartialEq)]
pub struct Purge {
    pub files: i64,
    pub bytes: f64,
    /// When the first of them go.
    pub next: f64,
    pub stale_days: i64,
    /// Those a running job uses, put off.
    pub deferred: i64,
    /// When the newest was listed; None from an older tool.
    pub listed: Option<f64>,
    /// Whether that host's cleanup removes; an older tool always did.
    pub enforced: bool,
}

fn people(prometheus: &Prometheus, metric: &str) -> Result<IndexMap<Person, f64>, Error> {
    let found = series(prometheus, metric, ["user"], At::Now)?;
    let each = found.into_iter();
    Ok(each
        .map(|((host, [user]), value)| ((host, user), value))
        .collect())
}

fn hosts(prometheus: &Prometheus, metric: &str) -> Result<IndexMap<String, f64>, Error> {
    let found = series(prometheus, metric, [], At::Now)?;
    let each = found.into_iter();
    Ok(each.map(|((host, []), value)| (host, value)).collect())
}

impl Purge {
    pub fn collect(prometheus: &Prometheus) -> Result<IndexMap<Person, Self>, Error> {
        let listed = people(prometheus, "scratch_space_purge_due_files")?;
        let bytes = people(prometheus, "scratch_space_purge_due_bytes")?;
        let next = people(prometheus, "scratch_space_purge_next_timestamp_seconds")?;
        let deferred = people(prometheus, "scratch_space_purge_deferred_files")?;
        let newest = people(prometheus, "scratch_space_purge_listed_timestamp_seconds")?;
        let stale = hosts(prometheus, "scratch_space_purge_stale_days")?;
        let enforced = hosts(prometheus, "scratch_space_purge_enforced")?;
        let mut found = IndexMap::new();
        for (person, files) in listed {
            let next = next.get(&person).copied().unwrap_or(0.0);
            if files <= 0.0 || next == 0.0 {
                continue;
            }
            let whole = |of: Option<&f64>| of.map_or(0, |value| truncate(*value));
            let purge = Purge {
                files: truncate(files),
                bytes: bytes.get(&person).copied().unwrap_or(0.0),
                next,
                stale_days: whole(stale.get(&person.0)),
                deferred: whole(deferred.get(&person)),
                listed: newest.get(&person).copied(),
                enforced: enforced.get(&person.0).is_some_and(|value| *value != 0.0),
            };
            found.insert(person, purge);
        }
        Ok(found)
    }

    /// Its key in the record of the notices: a new date is a new notice.
    pub fn key(&self, (host, user): &Person) -> String {
        format!("purge {host} {user} {}", day(local(truncate(self.next))))
    }

    /// Whether someone told at `last` has files listed since and is due another notice.
    pub fn is_due_again(&self, last: Option<f64>, now: f64) -> bool {
        let newer = self.listed.filter(|listed| *listed != 0.0).zip(last);
        newer.is_some_and(|(listed, last)| listed > last && now - last >= PURGE_AGAIN)
    }

    pub fn message(&self) -> String {
        let korean = Language::Korean;
        let when = day(local(truncate(self.next)));
        let (days, bytes) = (self.stale_days, size(self.bytes));
        let listed = files(ct_text::number::float(self.files), korean);
        let mut lines = vec![format!(
            "삭제 예정: {days}일 넘게 쓰지 않은 {listed} ({bytes}), {when}부터"
        )];
        if self.deferred != 0 {
            let deferred = count(ct_text::number::float(self.deferred), "개", korean);
            lines.push(format!(
                "그중 연기: {deferred} (실행 중인 잡이 쓰는 파일, {days}일 연기)"
            ));
        }
        lines.join("\n")
    }
}

/// What the cleanup's last run removed of a person's.
#[derive(Debug, Clone, PartialEq)]
pub struct Removed {
    pub files: i64,
    pub bytes: f64,
    pub at: f64,
}

impl Removed {
    pub fn collect(prometheus: &Prometheus) -> Result<IndexMap<Person, Self>, Error> {
        let at = people(
            prometheus,
            "scratch_space_purge_user_removed_timestamp_seconds",
        )?;
        let files = people(prometheus, "scratch_space_purge_user_removed_files")?;
        let bytes = people(prometheus, "scratch_space_purge_user_removed_bytes")?;
        let each = at.into_iter().filter_map(|(person, at)| {
            let files = files.get(&person).copied().filter(|files| *files != 0.0)?;
            let removed = Removed {
                files: truncate(files),
                bytes: bytes.get(&person).copied().unwrap_or(0.0),
                at,
            };
            Some((person, removed))
        });
        Ok(each.collect())
    }

    /// Its key in the record of the notices: once for each run.
    pub fn key(&self, (host, user): &Person) -> String {
        format!("purged {host} {user} {}", truncate(self.at))
    }

    /// What went, then its units, the largest first, where the host's record of the run was read.
    pub fn message<'p>(&self, parts: impl ExactSizeIterator<Item = (&'p str, f64)>) -> String {
        let removed = files(ct_text::number::float(self.files), Language::Korean);
        let mut lines = vec![format!("정리 완료: {removed} ({})", size(self.bytes))];
        lines.extend(part_lines(parts));
        lines.join("\n")
    }
}

/// When each person's latest notice first reached them, of the record of the notices.
pub fn purge_told_at(told: &Told) -> BTreeMap<Person, f64> {
    let mut found: BTreeMap<Person, f64> = BTreeMap::new();
    for (key, at) in told {
        let at = match at {
            Json::Bool(told) => Some(f64::from(u8::from(*told))),
            other => other.as_float(),
        };
        if let ["purge", host, user, _] = key.split(' ').collect::<Vec<_>>()[..]
            && let Some(at) = at
        {
            let last = found.entry((host.to_owned(), user.to_owned()));
            let last = last.or_insert(0.0);
            *last = last.max(at);
        }
    }
    found
}

/// The textfile of the record; `missed` the keys of the notices nobody got yet.
pub fn purge_told_metrics(told: &Told, missed: &[String]) -> String {
    let labels = |(host, user): &Person, name: &str| {
        Series::new(name, &[("scratch_host", host), ("user", user)])
    };
    let last = purge_told_at(told);
    let mut values: BTreeMap<Series, String> = last
        .iter()
        .map(|(person, at)| (labels(person, PURGE_TOLD), truncate(*at).to_string()))
        .collect();
    let missed: Told = missed.iter().map(|key| (key.clone(), 0.into())).collect();
    let missed = purge_told_at(&missed);
    values.extend(
        missed
            .keys()
            .map(|person| (labels(person, PURGE_MISSED), "1".to_owned())),
    );
    render(&values)
}
