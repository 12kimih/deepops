//! How many new SSH sessions each person opens on a login node, and the decision on the next:
//!
//! ```text
//! ssh-rate CONFIG account     PAM account (sshd): status 77 refuses this new login
//! ssh-rate CONFIG session     PAM open_session (sshd): counts this new session
//! ssh-rate CONFIG metrics     the counts and blocks for node_exporter
//! ssh-rate CONFIG lift LOGIN  a login's block and counts gone (an administrator, as root)
//! ```
//!
//! A gate runs it at every login and makes a refusal of status 77 alone: a fault here locks
//! nobody out. Past so many new sessions within the window a person's new logins are refused
//! for a while; a block soon after the last lasts longer than it, and a client that keeps on
//! trying while refused stays out, so a person who stops is free when the block ends and only a
//! loop is not. Only a new connection comes here: open sessions, and the channels of a
//! connection kept open, are neither counted nor refused. Nor are root, system and service
//! accounts, and those the config exempts.

mod config;
mod record;

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::{Series, render};
use ct_site::people::{Services, is_service_here};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::time::{self, OtherDay};
use ct_sys::{accounts, files, output};
use ct_term::measure::span;
use ct_text::i18n::Language;
use ct_text::number::{float, general, truncate};
use ct_text::text::repr;

pub use config::warn_sessions;
use config::{Config, MINUTE, Mode};
use record::{Held, Record};

/// The gate's one refusal; any other status lets the login in.
const REFUSE: u8 = 77;
const USAGE: &str = "usage: ssh-rate CONFIG account|session|metrics, ssh-rate CONFIG lift LOGIN";

/// Whether a login is never counted: root's, a system or service account's, an exempt one's, or
/// that of no account, which sshd refuses on its own.
///
/// Where the site facts do not say who is a service this is an error, and the login is let in,
/// uncounted: the gate refuses for one status alone.
fn is_exempt(login: &str, config: &Config) -> Result<bool, Failure> {
    if config.exempt.iter().any(|own| own == login) {
        return Ok(true);
    }
    let Some(account) = accounts::by_name(login) else {
        return Ok(true);
    };
    Ok(is_service_here(account.uid.as_raw().into())?)
}

/// The times that lie within the window that ends now.
fn recent(times: &[f64], now: f64, window: i64) -> Vec<f64> {
    let window = float(window);
    times
        .iter()
        .copied()
        .filter(|time| now - time < window)
        .collect()
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Login {
    Allowed,
    Refused,
}

/// What becomes of a new login, and the record after it.
fn decide(record: &Record, config: &Config, now: f64) -> (Login, Record) {
    let level = config.refuse_sessions;
    let mut after = Record {
        sessions: recent(&record.sessions, now, config.window()),
        refused: recent(&record.refused, now, config.window()),
        ..*record
    };
    if now < after.blocked_until {
        after.refused.push(now);
        if after.refused.len() >= level {
            // Still looping: out for one more period.
            let cap = after.block_start + float(config.block_max_minutes * MINUTE);
            let longer = after.blocked_until + float(config.block_minutes * MINUTE);
            after.blocked_until = longer.min(cap);
            after.refused.clear();
        }
        return (Login::Refused, after);
    }
    // The sessions before the last block's start were answered by it.
    let since = after
        .sessions
        .iter()
        .filter(|&&time| time >= after.block_start);
    if since.count() < level {
        after.refused.clear();
        return (Login::Allowed, after);
    }
    let repeats = if config.repeats(after.blocked_until, now) {
        after.repeats + 1
    } else {
        0
    };
    let blocked = Record {
        refused: vec![now],
        blocked_until: now + config.block_seconds(repeats),
        block_start: now,
        repeats,
        ..after
    };
    (Login::Refused, blocked)
}

/// The refusal's facts, a line each: what is refused until when, then so many new sessions
/// within so many minutes against the level. The one wording of it, sshd's and the message's.
pub fn refused_text(window: i64, count: usize, level: usize, until: &str) -> String {
    format!(
        "새 SSH 접속 차단: {until}까지\n이유: 최근 {window}분 새 접속 {count}번 (차단 기준 {level}번)"
    )
}

/// How the blocks grow: this one's place among the repeats, and how long the next lasts. None
/// where they do not.
fn repeat_text(config: &Config, repeats: i64) -> Option<String> {
    if config.block_factor <= 1.0 || config.repeat_hours == 0.0 {
        return None;
    }
    let next = span(
        truncate(config.block_seconds(repeats + 1)),
        Language::Korean,
    );
    Some(format!(
        "반복 차단: 최근 {}시간 안에 {}번째 (다음 차단 {next})",
        general(config.repeat_hours, 6),
        repeats + 1
    ))
}

/// The refusal as sshd shows it to the person.
fn message(record: &Record, config: &Config, now: f64) -> String {
    let local = |time: f64| time::local(truncate(time));
    let until = time::moment(local(record.blocked_until), local(now), OtherDay::Date);
    let level = config.refuse_sessions;
    let count = record.sessions.len().max(level);
    let mut lines = vec![refused_text(config.window_minutes, count, level, &until)];
    lines.extend(repeat_text(config, record.repeats));
    lines.extend((!config.docs_url.is_empty()).then(|| config.docs_url.clone()));
    lines.join("\n") + "\n"
}

fn account(config: &Config, login: &str, now: f64) -> Result<u8, Failure> {
    if config.mode != Mode::Refuse || is_exempt(login, config)? {
        return Ok(OK);
    }
    let mut held = Held::open(config, login)?;
    let (decision, record) = decide(&held.record, config, now);
    held.record = record;
    held.save()?;
    if decision == Login::Allowed {
        return Ok(OK);
    }
    // Shown by sshd to a password login. Where nobody reads it the login is refused all the same.
    drop(output::write(&message(&held.record, config, now)));
    Ok(REFUSE)
}

fn session(config: &Config, login: &str, now: f64) -> Result<u8, Failure> {
    if is_exempt(login, config)? {
        return Ok(OK);
    }
    let mut held = Held::open(config, login)?;
    held.record.sessions = recent(&held.record.sessions, now, config.window());
    held.record.sessions.push(now);
    held.save()?;
    Ok(OK)
}

/// Each person's new sessions within the window and, while blocked, until when: the count and
/// the times only, never an address or a session's details.
fn metrics(config: &Config, now: f64) -> Result<u8, Failure> {
    // The decision on a login stands on them too, and without them lets everybody in: a run that
    // cannot read them is no success.
    Services::of_host()?;
    let mut values = BTreeMap::new();
    let mut put = |name: &str, user: Option<&str>, value: i64| {
        let labels: Vec<(&str, &str)> = user.map(|user| ("user", user)).into_iter().collect();
        values.insert(Series::new(name, &labels), value.to_string());
    };
    let count = |n: usize| i64::try_from(n).unwrap_or(i64::MAX);
    put("ssh_rate_warn_sessions", None, count(config.warn_sessions));
    put(
        "ssh_rate_refuse_sessions",
        None,
        count(config.refuse_sessions),
    );
    put("ssh_rate_window_seconds", None, config.window());
    put(
        "ssh_rate_last_success_timestamp_seconds",
        None,
        truncate(now),
    );
    for login in people(&config.state_dir)? {
        let held = Held::open(config, &login)?;
        let new = recent(&held.record.sessions, now, config.window()).len();
        // Where nobody is refused, a block left from when somebody was is none.
        let until = match config.mode {
            Mode::Refuse => held.record.blocked_until,
            Mode::Warn => 0.0,
        };
        // A block's end is kept for as long as the next one would be a repeat.
        if new == 0 && until <= now && !config.repeats(until, now) {
            held.remove()?;
            continue;
        }
        put("ssh_rate_new_sessions", Some(&login), count(new));
        if until > now {
            let record = &held.record;
            put(
                "ssh_rate_blocked_until_seconds",
                Some(&login),
                truncate(until),
            );
            put(
                "ssh_rate_block_start_seconds",
                Some(&login),
                truncate(record.block_start),
            );
            put("ssh_rate_block_repeats", Some(&login), record.repeats);
        }
    }
    files::write_textfile(&config.textfile, &render(&values), None)?;
    Ok(OK)
}

/// Everybody with a record, in order.
fn people(directory: &Path) -> Result<Vec<String>, Failure> {
    if !directory.is_dir() {
        return Ok(Vec::new());
    }
    let failed = |error| Failure::file(directory, error);
    let mut found = Vec::new();
    for entry in fs::read_dir(directory).map_err(failed)? {
        let name = entry.map_err(failed)?.file_name();
        let name = name.to_string_lossy().into_owned();
        if !name.starts_with('.') {
            found.push(name);
        }
    }
    found.sort();
    Ok(found)
}

/// A login's block, its repeats and counts gone: the next login starts afresh.
fn lift(config: &Config, login: &str) -> Result<u8, Failure> {
    if login.is_empty() || login.starts_with('.') || login.contains('/') {
        output::say(&format!("ssh-rate: not a login: {}", repr(login)));
        return Ok(CANNOT_RUN);
    }
    if !config.state_dir.join(login).exists() {
        output::write(&format!("ssh-rate: {login} has no count or block here\n"))?;
        return Ok(OK);
    }
    let held = Held::open(config, login)?;
    let what = if held.record.blocked_until > time::now() {
        "block lifted"
    } else {
        "counts cleared"
    };
    held.remove()?;
    output::write(&format!("ssh-rate: {login}: {what}\n"))?;
    Ok(OK)
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "every program's main is given its arguments"
)]
pub fn main(words: Vec<String>) -> ExitCode {
    run_main("ssh-rate", || {
        let (path, act) = match words.as_slice() {
            [path, act, login] if act == "lift" => return lift(&Config::load(path)?, login),
            [path, act] if matches!(act.as_str(), "account" | "session" | "metrics") => (path, act),
            _ => {
                output::say(USAGE);
                return Ok(CANNOT_RUN);
            }
        };
        let config = Config::load(path)?;
        let now = time::now();
        if act == "metrics" {
            return metrics(&config, now);
        }
        // PAM's own items, which pam_exec exports: the service, and the person logging in. A
        // name that is no text is no account's.
        let item = |name: &str| env::var(name).unwrap_or_default();
        let login = item("PAM_USER");
        if item("PAM_SERVICE") != "sshd"
            || login.is_empty()
            || login.starts_with('.')
            || login.contains('/')
        {
            return Ok(OK);
        }
        if act == "account" {
            account(&config, &login, now)
        } else {
            session(&config, &login, now)
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: f64 = 1_800_000_000.0;

    fn config() -> Config {
        Config {
            mode: Mode::Refuse,
            window_minutes: 10,
            warn_sessions: 3,
            refuse_sessions: 5,
            block_minutes: 10,
            block_max_minutes: 60,
            block_factor: 1.0,
            repeat_hours: 0.0,
            exempt: Vec::new(),
            state_dir: "".into(),
            textfile: "".into(),
            docs_url: String::new(),
        }
    }

    fn opened(n: u32, at: f64) -> Record {
        Record {
            sessions: (0..n).map(|i| at - f64::from(n) + f64::from(i)).collect(),
            ..Record::default()
        }
    }

    #[test]
    fn a_person_who_stops_is_free_when_a_block_shorter_than_the_window_ends() {
        let config = Config {
            window_minutes: 30,
            ..config()
        };
        let (login, record) = decide(&opened(5, NOW), &config, NOW);
        assert_eq!((login, record.blocked_until), (Login::Refused, NOW + 600.0));
        assert_eq!(decide(&record, &config, NOW + 601.0).0, Login::Allowed);
    }

    #[test]
    fn a_loop_while_blocked_stays_out_up_to_the_cap() {
        let config = config();
        let (_, mut record) = decide(&opened(5, NOW), &config, NOW);
        for i in 1..200 {
            let (login, after) = decide(&record, &config, NOW + 10.0 * f64::from(i));
            assert_eq!(login, Login::Refused);
            record = after;
        }
        assert_eq!(
            record.blocked_until.total_cmp(&(NOW + 3600.0)),
            std::cmp::Ordering::Equal
        );
    }

    #[test]
    fn a_repeat_lasts_longer_up_to_the_cap_and_one_long_after_is_a_first() {
        let config = Config {
            block_factor: 2.0,
            repeat_hours: 24.0,
            block_max_minutes: 1440,
            ..config()
        };
        let (mut record, mut at, mut minutes) = (opened(5, NOW), NOW, Vec::new());
        for _ in 0..9 {
            let (_, after) = decide(&record, &config, at);
            minutes.push(truncate((after.blocked_until - after.block_start) / 60.0));
            at = after.blocked_until + 6.0;
            record = Record {
                sessions: opened(5, at).sessions,
                ..after
            };
        }
        assert_eq!(minutes, [10, 20, 40, 80, 160, 320, 640, 1280, 1440]);
        let later = at + 48.0 * 3600.0;
        record.sessions = opened(5, later).sessions;
        assert_eq!(decide(&record, &config, later).1.repeats, 0);
    }
}
