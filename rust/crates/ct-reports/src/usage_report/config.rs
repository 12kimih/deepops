//! The reports' config, checked whole before anything runs: a mistake in it is one line that names
//! it, never a run stopped half way through telling people.

use std::collections::BTreeSet;
use std::path::PathBuf;

use ct_notify::actions::Ledger;
use ct_notify::notices::Medium;
use ct_site::config::{Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{float, truncate};
use ct_usage::idle::Rule;

use crate::site_usage::{self, Source};
use crate::usage_bill::Bill;

const KEYS: Keys<'static> = Keys {
    needed: &[
        ("slack_token", Kind::Text),
        ("channel", Kind::Text),
        ("prometheus_url", Kind::Text),
        ("idle_hours", Kind::Number),
        ("idle_util_threshold", Kind::Number),
        ("user_map", Kind::Map),
        ("email_domain", Kind::Text),
        ("state_file", Kind::Text),
        ("admin_channel", Kind::Text),
        ("admin_mention", Kind::Text),
        ("repeat_idle_gpu_hours", Kind::Number),
        ("repeat_idle_share", Kind::Number),
        ("repeat_weeks", Kind::Whole),
        ("people", Kind::List),
        ("holds_on", Kind::Flag),
        ("stale_days", Kind::Whole),
    ],
    // Those added after configs were written: a host has the tool before its config is rewritten.
    optional: &[
        ("notify_medium", Kind::Text),
        ("success_textfile", Kind::Text),
        ("io_mounts", Kind::ListOrMap),
        ("io_minutes", Kind::Whole),
        ("io_busy", Kind::Number),
        ("io_cancel_after_hours", Kind::Number),
        ("io_cancel_window_hours", Kind::Number),
        ("dm_log_channel", Kind::Text),
        ("dm_metrics", Kind::Text),
        ("ssh_rate", Kind::Flag),
        ("purge_told_textfile", Kind::Text),
        ("io_login_host", Kind::Text),
        ("io_cancel_jobs", Kind::Text),
        ("io_end_processes", Kind::Text),
        ("gpu_per_node", Kind::Text),
        ("unrunnable", Kind::Text),
        ("idle_cancel", Kind::Text),
        ("scratch_removed", Kind::Map),
        ("bill", Kind::Map),
        ("fs_minutes", Kind::Whole),
        ("fs_cancel_jobs", Kind::Text),
        ("fs_end_processes", Kind::Text),
        ("sources", Kind::List),
        ("disk_mounts", Kind::Text),
        ("posts_with", Kind::Text),
        ("reports", Kind::List),
        ("actions_file", Kind::Text),
        ("actions_textfile", Kind::Text),
        ("actions_days", Kind::Whole),
        ("rejudged_textfile", Kind::Text),
    ],
    retired: &[
        "disk_top",
        "holds_from",
        "notify",
        "disk_notify",
        "disk_fill_mentions",
        "io_advice",
        "disk_fill",
        "disk_fill_top",
        "io_top_jobs",
        "notify_repeat_hours",
        "disk_repeat_days",
        "io_repeat_hours",
        "ssh_repeat_hours",
        "dm_text",
        "cancel_warn_text",
        "io_share",
        "cancel_warn_hours",
        "io_cancel_warn_hours",
        "cancel_after_hours",
        "notice_repeat_hours",
    ],
};
const HOUR: f64 = 3600.0;
const DAY: f64 = 24.0 * HOUR;

/// The rule on people who hold a disk.
pub(super) struct Io {
    pub mounts: Vec<String>,
    pub minutes: i64,
    /// How busy a disk is that nobody holds, for the hour's line.
    pub busy: f64,
    /// The hours of holding within the window that cancel; 0 never does.
    pub after_hours: f64,
    pub window_hours: f64,
    /// This host among Prometheus' series: its logins are named by process, and ended.
    pub login_host: String,
    pub jobs: Mode,
    pub processes: Mode,
}

/// The jobs that go for what an alert says of them, each rule by its mode.
pub(super) struct JobRules {
    pub gpu_per_node: Mode,
    pub unrunnable: Mode,
}

/// The weeks of idle GPUs that are an administrator's to look into.
pub(super) struct Repeats {
    pub gpu_hours: f64,
    pub share: f64,
    pub weeks: i64,
}

pub(super) struct Config {
    pub token: String,
    /// The status channel, "" for none.
    pub channel: String,
    pub prometheus: String,
    pub idle_hours: f64,
    /// In percent.
    pub threshold: f64,
    pub idle_cancel: Mode,
    /// Whom Slack knows by which ID or address.
    pub members: Map,
    pub email_domain: String,
    pub state_file: PathBuf,
    pub admin_channel: String,
    pub admin_mention: String,
    pub repeats: Repeats,
    pub people: BTreeSet<String>,
    /// Whether a person at their disk limit has their new jobs held too.
    pub holds: bool,
    pub stale_days: i64,
    pub medium: Medium,
    /// Where a run says it came through, `{run}` in it its name.
    pub success_textfile: String,
    pub io: Io,
    pub jobs: JobRules,
    pub fs: crate::fs_rule::Rule,
    /// The administrators' record of what people are told, "" for none.
    pub log_channel: String,
    pub dm_metrics: String,
    pub ssh_rate: bool,
    pub purge_told_textfile: String,
    /// How the record of what a scratch cleanup removed is reached.
    pub scratch_removed: Json,
    pub bill: Option<Bill>,
    pub sources: Vec<Source>,
    /// The mount points a site's storage message shows, as Prometheus matches them.
    pub disk_mounts: String,
    /// The target of the services one host runs at a time.
    pub posts_with: String,
    /// The runs this cluster has, by which its reports are pinned; None for all.
    pub reports: Option<Vec<String>>,
    pub ledger: Option<Ledger>,
    pub rejudged_textfile: String,
}

/// Why a text is no regular expression, for the mistakes made in writing a list of mounts, and where.
fn pattern_fault(pattern: &str) -> Option<String> {
    let mut open = Vec::new();
    let mut before: Option<char> = None;
    let mut chars = pattern.chars().enumerate();
    while let Some((at, c)) = chars.next() {
        match c {
            '\\' => {
                if chars.next().is_none() {
                    return Some(format!("bad escape (end of pattern) at position {at}"));
                }
            }
            '[' => {
                // A bracket right after the opening one stands for itself.
                let mut first = true;
                loop {
                    match chars.next() {
                        None => {
                            return Some(format!("unterminated character set at position {at}"));
                        }
                        Some((_, '^')) if first => continue,
                        Some((_, ']')) if !first => break,
                        Some((_, '\\')) => drop(chars.next()),
                        Some(_) => {}
                    }
                    first = false;
                }
            }
            '(' => open.push(at),
            ')' => {
                if open.pop().is_none() {
                    return Some(format!("unbalanced parenthesis at position {at}"));
                }
            }
            '*' | '+' | '?'
                if matches!(before, None | Some('(' | '|'))
                    && !(c == '?' && before == Some('(')) =>
            {
                return Some(format!("nothing to repeat at position {at}"));
            }
            _ => {}
        }
        before = Some(c);
    }
    let at = open.pop()?;
    Some(format!(
        "missing ), unterminated subpattern at position {at}"
    ))
}

fn removed(given: &Json) -> bool {
    let text = |key: &&str| given.get(key).as_str().is_some();
    let hosts = given.get("hosts").as_map();
    ["record", "key", "user", "known_hosts"].iter().all(text)
        && hosts.is_some_and(|hosts| hosts.iter().all(|(_, address)| address.as_str().is_some()))
}

impl Config {
    #[expect(clippy::too_many_lines, reason = "one key after another")]
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let given = require(path, KEYS)?;
        let wrong = |what: &str| Failure::CannotRun(format!("{path}: {what}"));
        let get = |key: &str| given.get(key).unwrap_or(&Json::Null);
        let text = |key: &str| get(key).text().to_owned();
        let number = |key: &str, none: f64| get(key).as_float().unwrap_or(none);
        let whole = |key: &str, none: i64| get(key).as_int().unwrap_or(none);
        let idle_hours = number("idle_hours", 0.0);
        if idle_hours <= 0.0 {
            return Err(wrong("idle_hours must be above 0"));
        }
        let (minutes, busy) = (whole("io_minutes", 15), number("io_busy", 0.9));
        if minutes < 5 || busy <= 0.0 || busy > 1.0 {
            return Err(wrong(
                "io_minutes must be 5 or more (the rates are 5-minute rates) and io_busy a fraction \
                 above 0, at most 1",
            ));
        }
        let medium = match given.get("notify_medium") {
            Some(medium) => Medium::read(medium, path)?,
            None => Medium::Slack,
        };
        let after_hours = number("io_cancel_after_hours", 0.0);
        let window_hours = number("io_cancel_window_hours", 3.0);
        if after_hours < 0.0 || after_hours > window_hours {
            return Err(wrong(
                "io_cancel_after_hours is 0 (never) or more, and at most io_cancel_window_hours",
            ));
        }
        let window = window_hours * HOUR;
        if float(minutes) * 60.0 > window || window > DAY {
            return Err(wrong(
                "io_cancel_window_hours holds io_minutes and is a day at most",
            ));
        }
        let mode = |key: &str, none: &str, allowed: Allowed| {
            let none = Json::from(none);
            Mode::read(given.get(key).unwrap_or(&none), key, path, allowed)
        };
        let io_jobs = mode("io_cancel_jobs", "enforce", Allowed::On)?;
        let io_processes = mode("io_end_processes", "enforce", Allowed::On)?;
        let jobs = JobRules {
            gpu_per_node: mode("gpu_per_node", "report", Allowed::On)?,
            unrunnable: mode("unrunnable", "report", Allowed::On)?,
        };
        let idle_cancel = mode("idle_cancel", "report", Allowed::Any)?;
        let fs = crate::fs_rule::Rule {
            jobs: mode("fs_cancel_jobs", "off", Allowed::Any)?,
            logins: mode("fs_end_processes", "off", Allowed::Any)?,
            minutes: whole("fs_minutes", 15),
        };
        if fs.minutes < 1 {
            return Err(wrong("fs_minutes must be 1 or more"));
        }
        // One written before gives a map of each mount to its throughput.
        let mounts: Vec<Json> = match get("io_mounts") {
            Json::Map(mounts) => mounts.keys().map(Json::from).collect(),
            mounts => mounts.items().to_vec(),
        };
        let mounts = mounts.iter().map(|mount| {
            let mount = mount.as_str().filter(|mount| mount.starts_with('/'));
            mount.map(str::to_owned)
        });
        let Some(mut mounts) = mounts.collect::<Option<Vec<String>>>() else {
            return Err(wrong("io_mounts are the measured mounts' paths"));
        };
        mounts.sort();
        let bill = Bill::read(get("bill"), path)?;
        let sources = site_usage::load(get("sources").items(), path)?;
        let disk_mounts = given.get("disk_mounts").map_or("/", Json::text).to_owned();
        if let Some(why) = pattern_fault(&disk_mounts) {
            return Err(wrong(&format!(
                "disk_mounts is a regex of mount points: {why}"
            )));
        }
        let scratch_removed = get("scratch_removed").clone();
        if scratch_removed.truthy() && !removed(&scratch_removed) {
            return Err(wrong(
                "scratch_removed holds record, key, user, known_hosts and hosts {name: address}",
            ));
        }
        let people = get("people").items().iter();
        Ok(Config {
            token: text("slack_token"),
            channel: text("channel"),
            prometheus: text("prometheus_url"),
            idle_hours,
            threshold: number("idle_util_threshold", 0.0),
            idle_cancel,
            members: get("user_map").as_map().cloned().unwrap_or_default(),
            email_domain: text("email_domain"),
            state_file: text("state_file").into(),
            admin_channel: text("admin_channel"),
            admin_mention: text("admin_mention"),
            repeats: Repeats {
                gpu_hours: number("repeat_idle_gpu_hours", 0.0),
                share: number("repeat_idle_share", 0.0),
                weeks: whole("repeat_weeks", 0),
            },
            people: people.map(|login| login.text().to_owned()).collect(),
            holds: get("holds_on").truthy(),
            stale_days: whole("stale_days", 0),
            medium,
            success_textfile: text("success_textfile"),
            io: Io {
                mounts,
                minutes,
                busy,
                after_hours,
                window_hours,
                login_host: text("io_login_host"),
                jobs: io_jobs,
                processes: io_processes,
            },
            jobs,
            fs,
            log_channel: text("dm_log_channel"),
            dm_metrics: text("dm_metrics"),
            ssh_rate: get("ssh_rate").truthy(),
            purge_told_textfile: text("purge_told_textfile"),
            scratch_removed: if scratch_removed.truthy() {
                scratch_removed
            } else {
                object([])
            },
            bill,
            sources,
            disk_mounts,
            posts_with: text("posts_with"),
            reports: given.get("reports").map(|runs| {
                runs.items()
                    .iter()
                    .map(|run| run.text().to_owned())
                    .collect()
            }),
            ledger: Ledger::of(&given),
            rejudged_textfile: text("rejudged_textfile"),
        })
    }

    /// The idle GPU rule, its window in seconds.
    pub(super) fn idle_rule(&self) -> Rule {
        Rule {
            window: truncate(self.idle_hours * HOUR),
            threshold: self.threshold,
        }
    }

    /// Whether this cluster makes people's notices: someone is told, or the administrators keep the
    /// record of what they would be, with a token to write it.
    pub(super) fn makes_notices(&self) -> bool {
        self.medium
            .makes(!self.log_channel.is_empty() && !self.token.is_empty())
    }

    /// Whether a notice made is sent anywhere: it needs a token as well.
    pub(super) fn sends_notices(&self) -> bool {
        self.makes_notices() && !self.token.is_empty()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_pattern_of_mounts_is_refused_as_written_wrong() {
        for (pattern, why) in [
            ("/", None),
            ("/|/home|/data[0-9]+", None),
            ("^/(home|data)$", None),
            ("/(?:a|b)?", None),
            ("[]a]+", None),
            (
                "/(home",
                Some("missing ), unterminated subpattern at position 1"),
            ),
            ("/home)", Some("unbalanced parenthesis at position 5")),
            ("*home", Some("nothing to repeat at position 0")),
            (
                "/data[0-9",
                Some("unterminated character set at position 5"),
            ),
            ("/a\\", Some("bad escape (end of pattern) at position 2")),
        ] {
            assert_eq!(pattern_fault(pattern).as_deref(), why, "{pattern}");
        }
    }
}
