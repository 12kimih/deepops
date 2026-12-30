//! The command line: which run is asked for, and what a cluster cannot do as asked.

use std::collections::BTreeMap;
use std::time::Duration;

use ct_cli::plain::{Arg, Parser};
use ct_notify::cards::set_teams;
use ct_notify::notices::Medium;
use ct_prom::Prometheus;
use ct_prom::api::At;
use ct_site::Site;
use ct_slurm::Slurm;
use ct_slurm::order::SiteOrder;
use ct_sys::exits::Failure;
use ct_sys::proc::{Call, outcome};
use ct_sys::{output, time};
use ct_text::Json;

use super::config::Config;
use super::period::day_span;
use super::{ANSWER, Asked, CONFIG, PROGRAM, Reports, is_member};
use crate::{days, words};

/// The runs beside the hourly one, by their options.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Which {
    Hourly,
    Weekly,
    Monthly,
    Disk,
    Morning,
    Io,
    Fs,
    Ssh,
    Bill,
    Alerts,
}

impl Which {
    const OTHERS: [(&'static str, Which); 9] = [
        ("weekly", Which::Weekly),
        ("monthly", Which::Monthly),
        ("disk", Which::Disk),
        ("morning", Which::Morning),
        ("io", Which::Io),
        ("fs", Which::Fs),
        ("ssh", Which::Ssh),
        ("bill", Which::Bill),
        ("alerts", Which::Alerts),
    ];

    fn name(self) -> &'static str {
        let found = Which::OTHERS.iter().find(|(_, which)| *which == self);
        found.map_or("hourly", |(name, _)| name)
    }
}

fn parser() -> Parser {
    let about = "Post a Slurm GPU usage report to Slack and tell the owners of jobs leaving their";
    let flag = |flag: &'static str, help: &'static str| Arg::flag(&[flag]).help(help);
    let args = vec![
        Arg::option(&["--config"]).default(CONFIG),
        flag("--dry-run", "print instead of posting"),
        Arg::option(&["--to"])
            .metavar("CHANNEL_OR_MEMBER")
            .help("post a preview there instead; notifies, cancels and records nothing"),
        flag("--weekly", "post the weekly per-person summary instead"),
        flag("--monthly", "post the last month's GPU usage instead"),
        flag("--disk", "post the daily disk usage report instead"),
        flag(
            "--morning",
            "tell the people the reports' runs found something about instead",
        ),
        flag("--io", "tell who drives an NFS export's load instead"),
        flag(
            "--fs",
            "end what holds a shared filesystem instead (or say what it would)",
        ),
        flag("--ssh", "tell who opens too many new SSH sessions instead"),
        flag(
            "--bill",
            "mail the usage bill of the last period that ended instead",
        ),
        flag(
            "--alerts",
            "tell the people the firing alerts name as the ones to act instead",
        ),
        flag("--force", "with --bill: mail it even if that period was sent"),
        Arg::option(&["--settle"]).metavar("PERIOD").help(
            "with --bill: note the bill of PERIOD (YYYYMMDD_YYYYMMDD), whose sending no run saw to its \
             end, as sent, a recipient having it; nothing is mailed",
        ),
        Arg::option(&["--day"]).metavar("YYYY-MM-DD").help(
            "with --disk: the report of that day, not of the last one, from what Prometheus held then",
        ),
    ];
    let names = Which::OTHERS.map(|(name, _)| name);
    Parser::new(PROGRAM, about, args).exclusive(&names)
}

/// A day of a command line, which has ended.
fn past_day(text: &str) -> Result<String, String> {
    if days::parse(text).is_none() {
        return Err(format!("{} is not YYYY-MM-DD", ct_text::text::repr(text)));
    }
    if day_span(text, None).1 > time::now() {
        return Err(format!("{text} has not ended"));
    }
    Ok(text.to_owned())
}

/// The teams of each person from Slurm's metrics, which name them after each person in the
/// messages; none where nothing answers: a message goes without them.
fn teams(config: &Config) -> BTreeMap<String, String> {
    const TEAMS: &str = "max by (user, teams) (slurm_user_teams)";
    let prometheus = Prometheus::new(&config.prometheus, ANSWER, "");
    let found = prometheus.query(TEAMS, At::Now).unwrap_or_default();
    let label = |series: &Json, name: &str| series.dig(&["metric", name]).text().to_owned();
    let named = found
        .iter()
        .map(|series| (label(series, "user"), label(series, "teams")));
    named.collect()
}

/// Whether another host posts the status messages now: the target of the services one host runs at
/// a time is not active here. A preview posts wherever it runs.
fn stands_by(config: &Config, asked: &Asked) -> Result<bool, Failure> {
    let target = &config.posts_with;
    if target.is_empty() || asked.is_preview() {
        return Ok(false);
    }
    let call = Call::new(["systemctl", "is-active", target], Duration::from_secs(10));
    let done = outcome(call);
    let said = ct_text::text::strip(&done.stdout);
    let states = [
        "active",
        "inactive",
        "failed",
        "activating",
        "deactivating",
        "unknown",
    ];
    if !states.contains(&said) {
        let why = [ct_text::text::strip(&done.stderr), said]
            .into_iter()
            .find(|why| !why.is_empty())
            .map_or_else(|| done.status.to_string(), str::to_owned);
        return Err(Failure::NoAnswer(format!(
            "systemctl is-active {target}: {why}"
        )));
    }
    Ok(said != "active")
}

/// Refuses what this cluster cannot do as asked.
fn check(
    parser: &Parser,
    config: &Config,
    asked: &Asked,
    which: Which,
    posts: bool,
) -> Result<(), Failure> {
    let (makes, to) = (config.makes_notices(), asked.to.is_some());
    if !makes && (which == Which::Ssh || (matches!(which, Which::Io | Which::Alerts) && to)) {
        return Err(parser.refuse(
            "this cluster tells no one (notify_medium none) and keeps no record of it (dm_log_channel): \
             --ssh, --alerts and a preview of --io only make a person's notice",
        ));
    }
    if matches!(which, Which::Weekly | Which::Monthly | Which::Disk) && !posts && !to {
        return Err(parser.refuse(
            "this cluster has no status channel (channel): --weekly, --monthly and --disk only report",
        ));
    }
    if !makes && !posts && to {
        return Err(parser.refuse(
            "this cluster makes no person's notice (notify_medium none, no dm_log_channel) and has no \
             status channel (channel): --to only reports",
        ));
    }
    Ok(())
}

pub(super) fn run(arguments: &[String]) -> Result<(), Failure> {
    let parser = parser();
    let given = parser.parse(arguments)?;
    let asked = Asked {
        dry_run: given.on("dry_run"),
        to: given
            .text("to")
            .filter(|to| !to.is_empty())
            .map(str::to_owned),
        day: match given.text("day").map(past_day) {
            None => None,
            Some(Ok(day)) => Some(day),
            Some(Err(why)) => return Err(parser.refuse(&format!("argument --day: {why}"))),
        },
        force: given.on("force"),
        settle: given.text("settle").map(str::to_owned),
    };
    let others = Which::OTHERS.iter();
    let which = others.clone().find(|(name, _)| given.on(name));
    let which = which.map_or(Which::Hourly, |(_, which)| *which);
    if asked.day.is_some() && which != Which::Disk {
        return Err(parser.refuse("--day goes with --disk"));
    }
    let config = Config::load(given.text("config").unwrap_or_default())?;
    if asked.force && which != Which::Bill {
        return Err(parser.refuse("--force goes with --bill"));
    }
    if asked.settle.is_some() && (which != Which::Bill || asked.force || asked.dry_run) {
        return Err(parser.refuse("--settle goes with --bill alone"));
    }
    if which == Which::Bill && asked.to.is_some() {
        return Err(parser.refuse("--bill takes --dry-run, --force and --settle alone"));
    }
    if which == Which::Bill && config.bill.is_none() {
        return Err(parser.refuse(
            "this cluster mails no usage bill (bill in the config, slurm_usage_report_bill_recipients)",
        ));
    }
    if asked.to.as_deref().is_some_and(is_member) && config.medium == Medium::None {
        return Err(parser.refuse(
            "this cluster tells no one (notify_medium none): --to previews in a channel, not to a person",
        ));
    }
    set_teams(teams(&config));
    let site = Site::load();
    let slurm = Slurm::from_env();
    let reports = Reports {
        stands_by: stands_by(&config, &asked)?,
        config: &config,
        asked: &asked,
        site: &site,
        slurm: &slurm,
        order: SiteOrder::of(&site),
    };
    let only_of_the_site = [Which::Weekly, Which::Monthly, Which::Disk, Which::Morning];
    if reports.stands_by && only_of_the_site.contains(&which) {
        return reports.succeeded(which.name());
    }
    check(
        &parser,
        &config,
        &asked,
        which,
        !reports.channel().is_empty(),
    )?;
    // The window of each person's actions moves on every run, an action or none.
    if let Some(ledger) = config.ledger.as_ref().filter(|_| !asked.is_preview())
        && let Err(why) = ledger.publish(time::now())
    {
        let why = words::of(&why);
        output::say(&format!(
            "{PROGRAM}: the actions kept for each person: {why}"
        ));
    }
    match which {
        Which::Hourly => reports.hourly(),
        Which::Weekly => reports.weekly(),
        Which::Monthly => reports.monthly(),
        Which::Disk => reports.disk(),
        Which::Morning => reports.morning(),
        Which::Io => reports.io(),
        Which::Fs => reports.fs(),
        Which::Ssh => reports.ssh(),
        Which::Bill => reports.bill(),
        Which::Alerts => reports.alerts(),
    }?;
    reports.succeeded(which.name())
}
