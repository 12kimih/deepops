//! `usage submit`: whether a new job of a person's would be refused now, and why: their queued
//! and running jobs against the caps Slurm holds them to, a hold at a disk limit, and the end of
//! their membership, each from its enforcer's own code.

use std::process::ExitCode;

use ct_cli::{Command, Opt, run_main};
use ct_site::Site;
use ct_slurm::Kind;
use ct_sys::exits::Judges;
use ct_sys::signals;
use ct_text::json::Map;

use crate::disk_report;
use crate::rules::{self, Asked, Row, State, Unread};
use crate::usage::{Context, JSON_NOTE, Lines, Shown, table};

const NAME: &str = "usage submit";

pub fn command() -> Command {
    let options = vec![
        Opt::user("NAME", "someone else's figures instead of yours"),
        Opt::json("one object, schema 1 (below)"),
    ];
    let summary = "whether a new job of yours would be refused: the queued-job cap and the submit holds, with why";
    Command {
        machine: Some("--json"),
        notes: vec![JSON_NOTE.into()],
        summary_ko: "실행 자원 한도, 제출 잡 한도, 새 잡 거부 여부와 이유".into(),
        judges: Judges::Risk,
        ..Command::new(NAME, summary, options)
    }
}

/// What runs and what is queued against Slurm's caps, the disk hold and the membership's end.
fn rows(asked: &Asked<'_>) -> Vec<Row> {
    const CAPS: [&str; 2] = ["running-limits", "queued-jobs"];
    let mut out: Vec<Row> = if rules::has_caps(asked.rules) {
        let caps = asked.slurm.load(Kind::JobsDetail).and_then(|jobs| {
            Ok(vec![
                rules::running(asked, &jobs)?,
                rules::queued(asked, &jobs)?,
            ])
        });
        caps.unwrap_or_else(|error| {
            let why = error.to_string();
            CAPS.map(|rule| Row::unknown(asked.language, rule, &why))
                .to_vec()
        })
    } else {
        CAPS.map(|rule| Row::off(asked.language, rule)).to_vec()
    };
    let or_unknown = |rule, found: Result<Row, Unread>| {
        found.unwrap_or_else(|why| Row::unknown(asked.language, rule, why.why()))
    };
    let mut disk = or_unknown("disk", disk_report::measure(asked));
    if disk.state == State::Warn {
        // Past a warning level alone: that holds nobody, at any place.
        disk.state = State::Ok;
        for part in &mut disk.parts {
            part.state = State::Ok;
        }
    }
    out.push(disk);
    out.push(or_unknown("membership-end", rules::membership(asked)));
    out
}

pub fn main(words: Vec<String>) -> ExitCode {
    run_main(NAME, || {
        let site = Site::load();
        let (args, theme) = command().parse(&site, words)?;
        let context = Context::of(site, args.text("user"), None)?;
        let rows = rows(&context.asked());
        signals::check()?;
        let shown = Shown {
            command: NAME,
            user: &context.user,
            rows: &rows,
            figures: Map::new(),
        };
        shown.emit(args.on("json"), || {
            let title = format!("Submissions of {}", context.user);
            table(&rows, &theme, &title, Lines::Every)
        })
    })
}
