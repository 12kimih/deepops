//! `host-evidence`: the facts of a host its alerts state and no exporter gives, every minute,
//! and the end of what its rules forbid there.
//!
//! An alert states the facts of its moment: who, what, how much. Which series there are, and
//! what each says, is in docs/deepops and beside each function here. A source that is not there
//! is left out and never fails the run; one that is there and does not answer is said on
//! standard error and left out the same way, so one hung nvidia-smi does not cost the other
//! facts. Beside the processes and containers a rule ends it changes nothing.

mod answers;
mod boot;
mod config;
mod gpu;
mod journal;
mod memory;
mod network;
mod outside;
mod units;

use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::{self, Series};
use ct_site::enforcement::Mode;
use ct_site::people::Services;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, procfs, time};
use ct_text::number::truncate;
use nix::time::{ClockId, clock_gettime};

use crate::forbidden::{Values, ended_series};
use crate::{leftovers, load};
use answers::Answers;
use config::Config;
use outside::People;

/// The series of a run.
#[derive(Debug, Default)]
struct Report(Values);

impl Report {
    fn put(&mut self, name: &str, labels: &[(&str, &str)], value: impl std::fmt::Display) {
        self.0.insert(Series::new(name, labels), value.to_string());
    }

    fn info(&mut self, name: &str, labels: &[(&str, &str)]) {
        self.put(name, labels, 1);
    }
}

/// The moment of a run.
#[derive(Debug, Clone, Copy)]
struct Moment {
    /// Seconds since 1970.
    now: f64,
    /// Seconds since the boot, the time the host slept in them.
    uptime: f64,
}

/// A clock of the kernel's, in seconds.
fn clock(id: ClockId) -> Result<f64, Failure> {
    let time = clock_gettime(id).map_err(|error| Failure::File {
        path: None,
        error: error.into(),
    })?;
    Ok(std::time::Duration::from(time).as_secs_f64())
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let [path] = arguments else {
        return usage();
    };
    if path.starts_with('-') {
        return usage();
    }
    run_main("host-evidence", || {
        let config = Config::load(path)?;
        let values = collect(&config)?;
        let text = textfile::render(&values);
        files::write_textfile(Path::new(&config.textfile), &text, None)?;
        Ok(OK)
    })
}

fn usage() -> ExitCode {
    output::say("usage: host-evidence CONFIG.json");
    ExitCode::from(CANNOT_RUN)
}

/// deepops' service accounts. Where the site facts do not say, nothing is ended of anybody or
/// counted as a person's in this run, which says so; its other facts stand.
fn services_of(config: &Config, report: &mut Report) -> Services {
    let read = config
        .site_info
        .as_deref()
        .map_or_else(Services::of_host, Services::read);
    read.unwrap_or_else(|error| {
        crate::told(&format!(
            "{error}: nobody is taken for a person, nothing is ended"
        ));
        report.put("host_evidence_site_facts_unread", &[], 1);
        Services::Unknown
    })
}

/// This host's series.
fn collect(config: &Config) -> Result<Values, Failure> {
    let mut report = Report::default();
    let mut answers = Answers::default();
    let proc_root = Path::new(&config.proc_root);
    journal::report(proc_root, &mut report)?;
    let rule = outside::JobsOnly::read(&config.jobs_only)?;
    report.put("host_evidence_jobs_only", &[], u8::from(rule.is_some()));
    let services = services_of(config, &mut report);
    let moment = Moment {
        uptime: clock(ClockId::CLOCK_BOOTTIME)?,
        now: time::now(),
    };
    let now = moment.now;
    let kept = textfile::parse(&procfs::read(Path::new(&config.textfile)).unwrap_or_default());
    // The GPU processes first: their rule names the card.
    let people = People::new(config.people.unwrap_or((1, 0)), &services, &config.subuid);
    let (ended, left) = gpu::enforce(config, &mut answers, &people, moment, &mut report);
    gpu::types(config, &mut answers, &mut report);
    report.0.extend(ended_series(gpu::RULE, &ended, &kept, now));
    if let Some(rule) = rule {
        let people = People::new(rule.span, &services, &config.subuid);
        let gone = outside::enforce(config, &rule, &people, moment, &mut report);
        report
            .0
            .extend(ended_series(outside::RULE, &gone, &kept, now));
    }
    if let Some(docker) = config
        .docker
        .as_ref()
        .filter(|docker| docker.mode != Mode::Off)
    {
        outside::containers(docker, &people, &kept, now, &mut report);
    }
    if let Some(rule) = &config.login_leftovers {
        report
            .0
            .extend(leftovers::run(rule, &kept, now, proc_root)?);
    }
    if let Some(rule) = &config.login_load {
        report.0.extend(load::run(rule, &kept, now, proc_root)?);
    }
    gpu::list(&left, &mut report);
    memory::report(config, &kept, now, &mut report);
    units::failed(config, &mut answers, &mut report);
    let boot_units = units::of_the_boot(config, &mut answers);
    units::stopped(&boot_units, &mut report);
    network::missing_tables(config, &mut answers, &mut report);
    network::dns_servers(config, &mut report);
    boot::report(config, &mut answers, moment.uptime, &mut report);
    let uptime = clock(ClockId::CLOCK_MONOTONIC)?;
    units::restarted(&boot_units, uptime, now, &mut report);
    answers.report(&kept, now, &mut report);
    report.put(
        "host_evidence_last_success_timestamp_seconds",
        &[],
        truncate(now),
    );
    Ok(report.0)
}
