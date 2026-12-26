//! Every rule for one person, in the order of the table of them.

use std::rc::Rc;

use ct_site::rules::RULES;
use ct_slurm::{Error, Kind, Reply};
use ct_text::i18n::say;

use super::login::{self, Sample, login};
use super::{Asked, Row, Unread, has_caps, jobs, told};
use crate::person_alerts::Firing;
use crate::{disk_report, idle, io_report, person_alerts};

/// Where a person is asked about.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Measured {
    /// On a host whose login limits are theirs.
    Here,
    /// Elsewhere, where nobody has a user slice to look at.
    Elsewhere,
}

/// What Slurm said of the jobs, for the rules that read them.
type Jobs = Result<Rc<Reply>, Error>;

/// One rule for the person, but for the login limits. A rule that reads the jobs is off where
/// the cluster has none of it.
fn measure(
    asked: &Asked<'_>,
    rule: &'static str,
    jobs: &Jobs,
    firing: &Firing,
) -> Result<Row, Unread> {
    let jobs = || jobs.as_ref().map_err(|error| Unread::from(error.clone()));
    match rule {
        "gpu-idle" if asked.part("gpu_idle").is_some() => idle::measure(asked, Some(jobs()?)),
        "disk" => disk_report::measure(asked),
        "scratch-purge" => told::scratch(asked),
        "io-heavy" => io_report::measure(asked),
        "ssh-rate" => told::ssh(asked),
        "container-cache" => told::container_cache(asked),
        "running-limits" if has_caps(asked.rules) => Ok(jobs::running(asked, jobs()?)?),
        "queued-jobs" if has_caps(asked.rules) => Ok(jobs::queued(asked, jobs()?)?),
        "membership-end" => told::membership(asked),
        rule => match person_alerts::Kind::of(rule) {
            Some(kind) => person_alerts::measure(asked, kind, firing),
            None => Ok(Row::off(asked.language, rule)),
        },
    }
}

/// Where the person stands against every rule. A source that does not answer makes its rule
/// unknown, never ok, and hides no other.
pub fn overview(asked: &Asked<'_>, measured: Measured) -> Vec<Row> {
    const LOGIN: &str = "login-limits";
    let language = asked.language;
    let limited = asked.part("login").is_some();
    // The CPU's sample begins first and runs while the other rules read their sources. One that
    // cannot be read says so when the limits are measured.
    let sample = (limited && measured == Measured::Here)
        .then(|| Sample::begin(asked.uid).ok())
        .flatten();
    // A cluster without Slurm asks none.
    let jobs = if asked.part("gpu_idle").is_some() || has_caps(asked.rules) {
        asked.slurm.load(Kind::JobsDetail)
    } else {
        Ok(Rc::default())
    };
    let firing = Firing::default();
    let or_unknown = |rule: &'static str, found: Result<Row, Unread>| {
        found.unwrap_or_else(|why| Row::unknown(language, rule, why.why()))
    };
    let others = RULES
        .iter()
        .map(|rule| rule.id)
        .filter(|&rule| rule != LOGIN);
    let mut rows: Vec<Row> = others
        .map(|rule| or_unknown(rule, measure(asked, rule, &jobs, &firing)))
        .collect();
    let limits = match measured {
        Measured::Elsewhere if limited => Ok(login::elsewhere(asked, say(language, "로그인 노드"))),
        _ => login(asked, sample).map_err(Unread::from),
    };
    let place = RULES.iter().position(|rule| rule.id == LOGIN);
    rows.insert(place.unwrap_or(rows.len()), or_unknown(LOGIN, limits));
    rows
}
