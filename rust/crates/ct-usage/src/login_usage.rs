//! `usage login-node`: a person's CPU, memory, tasks and /tmp on this login node against the
//! limits a person has there.

use std::process::ExitCode;

use ct_cli::{Command, Opt, run_main};
use ct_site::Site;
use ct_sys::exits::Judges;
use ct_sys::signals;
use ct_text::json::Map;

use crate::rules;
use crate::usage::{Context, JSON_NOTE, Lines, Shown, table};

const NAME: &str = "usage login-node";

pub fn command() -> Command {
    let options = vec![
        Opt::user("NAME", "someone else's figures instead of yours"),
        Opt::json("one object, schema 1 (below)"),
    ];
    let summary =
        "your CPU, memory, tasks and /tmp on this login node against the per-person limits";
    Command {
        machine: Some("--json"),
        notes: vec![JSON_NOTE.into()],
        summary_ko: "이 로그인 노드의 내 CPU, 메모리, 프로세스 수, /tmp 사용량과 사용자별 한도"
            .into(),
        judges: Judges::Risk,
        ..Command::new(NAME, summary, options)
    }
}

pub fn main(words: Vec<String>) -> ExitCode {
    run_main(NAME, || {
        let site = Site::load();
        let (args, theme) = command().parse(&site, words)?;
        let context = Context::of(site, args.text("user"), None)?;
        let asked = context.asked();
        let rows = [rules::login(&asked, None)?];
        signals::check()?;
        let shown = Shown {
            command: NAME,
            user: &context.user,
            rows: &rows,
            figures: Map::new(),
        };
        shown.emit(args.on("json"), || {
            let title = format!("Login node use of {}", context.user);
            table(&rows, &theme, &title, Lines::Every)
        })
    })
}
