//! Slurm's own limits on a person's jobs: what may run at once, and how many may be queued.

use std::collections::{BTreeMap, BTreeSet};

use ct_site::rules::JobAccounts;
use ct_slurm::order::SiteOrder;
use ct_slurm::read::num;
use ct_slurm::{Error, Kind, Reply};
use ct_text::Json;
use ct_text::i18n::say;
use ct_text::number::float;

use super::{Asked, Part, Row, State, near, pieces};
use crate::qos::{Limit, MEMORY, person_limits};

const RUNNING: &str = "running-limits";
const QUEUED: &str = "queued-jobs";
/// The states of a job that counts toward a cap on submitted ones.
const COUNTED: [&str; 4] = ["PENDING", "RUNNING", "SUSPENDED", "CONFIGURING"];

/// What the person's jobs hold now against each limit they start within. At one, the next job
/// waits: the limit at work, and no risk. Off where there is none.
pub fn running(asked: &Asked<'_>, jobs: &Reply) -> Result<Row, Error> {
    let language = asked.language;
    let part = |limit: &Limit| {
        let figure = |n: i64| {
            if limit.what == MEMORY {
                ct_term::measure::size(float(n) * float(ct_slurm::sizes::MIB))
            } else {
                pieces(language, n)
            }
        };
        let cap = figure(limit.limit);
        // A quota of a QoS's own: all its jobs share it.
        let cap = limit.everyone.map_or(cap.clone(), |everyone| {
            let whole = if limit.team.is_empty() {
                "QoS 전체 {limit}, 사용 중 {all}"
            } else {
                "팀 전체 {limit}, 사용 중 {all}"
            };
            say(language, whole)
                .replace("{limit}", &cap)
                .replace("{all}", &figure(everyone))
        });
        let full = limit.everyone.unwrap_or(limit.used) >= limit.limit;
        let name = format!("{} {}", limit.place, say(language, &limit.what));
        let when = if full {
            say(language, "한도 도달: 다음 잡 대기")
        } else {
            ""
        };
        Part::new(name, figure(limit.used), cap, State::Ok).when(when)
    };
    let limits = person_limits(asked.user, jobs, &asked.slurm, asked.rules, asked.site)?;
    if limits.is_empty() {
        return Ok(Row::off(language, RUNNING));
    }
    Ok(Row::places(
        language,
        RUNNING,
        limits.iter().map(part).collect(),
    ))
}

/// The person's queued and running jobs by the name of what they count toward, a task of an
/// array counting one, as Slurm counts them.
fn counts<'a>(
    asked: &Asked<'_>,
    jobs: &'a Reply,
    toward: impl Fn(&'a Json) -> &'a str,
) -> BTreeMap<&'a str, i64> {
    let counted = |job: &&Json| {
        let states = job.get("job_state").items();
        job.get("user_name").text() == asked.user
            && states.iter().any(|state| COUNTED.contains(&state.text()))
    };
    let mut found = BTreeMap::new();
    for job in jobs.records().iter().filter(counted) {
        *found.entry(toward(job)).or_insert(0) += ct_slurm::jobs::tasks(job);
    }
    found
}

/// The person's jobs against each cap Slurm refuses a submission at: an association's, per
/// account, and a `QoS`'s per person. An account people's jobs are not charged to only while
/// the person has jobs in it.
pub fn queued(asked: &Asked<'_>, jobs: &Reply) -> Result<Row, Error> {
    let associations = asked.slurm.load(Kind::Associations)?;
    let qos = asked.slurm.load(Kind::Qos)?;
    let language = asked.language;
    let (rules, order) = (JobAccounts::of(asked.rules), SiteOrder::of(asked.site));
    let of_account = counts(asked, jobs, |job| job.get("account").text());
    let of_qos = counts(asked, jobs, |job| order.qos_counted(job.get("qos").text()));
    let has = |counts: &BTreeMap<&str, i64>, name: &str| counts.get(name).copied().unwrap_or(0);
    let own = associations.records().iter();
    let own = own.filter(|record| record.get("user").text() == asked.user);
    let (mut accounts, mut granted) = (BTreeMap::new(), BTreeSet::new());
    for record in own {
        granted.extend(record.get("qos").items().iter().map(Json::text));
        let account = record.get("account").text();
        if !rules.has(account) && has(&of_account, account) == 0 {
            continue;
        }
        if let Some(cap) = num(record.dig(&["max", "jobs", "total"])) {
            let least = accounts.entry(account).or_insert(cap);
            *least = cap.min(*least);
        }
    }
    let mut levels = BTreeMap::new();
    for record in qos.records() {
        let name = record.get("name").text();
        let cap = num(record.dig(&["limits", "max", "jobs", "per", "user"]));
        if let Some(cap) = cap.filter(|_| granted.contains(name) || has(&of_qos, name) != 0) {
            levels.insert(name, cap);
        }
    }
    let count = |n: i64| say(language, "{n}개").replace("{n}", &n.to_string());
    if accounts.is_empty() && levels.is_empty() {
        let all = count(of_account.values().sum());
        let none = say(language, "제한 없음");
        return Ok(Row::new(language, QUEUED, all, none, State::Ok));
    }
    let near = near(asked.rules);
    let part = |name: String, n: i64, cap: i64| {
        let (state, when) = if n >= cap {
            (State::Act, say(language, "새 잡 제출 거부"))
        } else if float(n) >= near * float(cap) {
            (State::Warn, say(language, "한도 근접"))
        } else {
            (State::Ok, "")
        };
        Part::new(name, count(n), count(cap), state).when(when)
    };
    let mut accounts: Vec<(&str, i64)> = accounts.into_iter().collect();
    accounts.sort_by_cached_key(|&(name, _)| order.account(name));
    let mut levels: Vec<(&str, i64)> = levels.into_iter().collect();
    levels.sort_by_cached_key(|&(name, _)| order.qos(name));
    let accounts = accounts
        .into_iter()
        .map(|(name, cap)| part(name.to_owned(), has(&of_account, name), cap));
    let levels = levels
        .into_iter()
        .map(|(name, cap)| part(format!("QoS {name}"), has(&of_qos, name), cap));
    Ok(Row::places(
        language,
        QUEUED,
        accounts.chain(levels).collect(),
    ))
}
