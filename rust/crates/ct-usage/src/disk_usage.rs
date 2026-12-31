//! `usage storage`: a person's space on each filesystem against its levels, their folders worth
//! cleaning and by size, their parts of the shared data, and their files on the scratch space due
//! to go. All from Prometheus, but for the scratch list, which is in the person's own directory.

mod draw;
mod read;

use std::io::ErrorKind;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::{Command, Opt, Said, run_main};
use ct_site::Site;
use ct_storage::{Error as Fault, scratch_space, scratch_space::Listed};
use ct_sys::exits::{CANNOT_RUN, Failure, Judges, UNKNOWN};
use ct_sys::{output, shares};
use ct_text::Json;
use ct_text::number::parse_int;

use self::read::Asked;
use crate::disk_report::{self, usage_command};
use crate::io_report::quoted;
use crate::rules::{self, Row};
use crate::usage::{Context, JSON_NOTE, Lines, Shown, table};

/// How long the scratch space may take to answer before its list is left out.
const SCRATCH_WAIT: Duration = Duration::from_secs(5);
/// What the scratch cleanup calls each person's list.
const LIST_NAME: &str = ".purge-list";

/// What the cluster does not run, the help leaves out.
fn note() -> Said {
    Said::from(
        "\
Sources, all read from Prometheus (nothing is measured here):
  space    the disk quota metrics: bytes and files on each counted filesystem, the warn
           level (a notice) and the limit (the kernel refuses the write past it; over
           NFS the error comes at a later write, at fsync or at close, so check them; a
           limit announced and not enforced yet, from the moment shown with it).
           The host itself answers `quota -s` with the live figures. An exception
           (a larger limit approved for a while) shows its factor and its end.
  folders  the folders worth cleaning: unused past the stale period, the largest and
           longest unused first, from each filesystem's last scan (its time shown; the
           scans run on their own schedules, not daily everywhere).
  sizes    all your folders by size (one level below your home), the largest first,
           with their files, as of the same scan: read it instead of running du,
           which loads the disk for everyone. Your home's own files (not in a folder)
           are the row of the home itself; past the largest folders the rest are one
           row.",
    )
    .and_where(
        "shared",
        " Your folders in a collaboration folder are listed as well.",
    )
    .and(
        "
",
    )
    .and_where(
        "shared",
        "  shared   the shared data you asked for (its ledger records who), the largest first:
           what a notice about the shared data's budget is about.
",
    )
    .and_where(
        "scratch",
        "  scratch  the scratch cleanup's list of your files unused for its stale period, each
           with the date it goes unless you use it (read or write) before.
",
    )
    .and("The Grafana dashboard \"Storage by person\" shows the same series over time.")
}

pub fn command() -> Command {
    let options = vec![
        Opt::user("NAME", "someone else's figures instead of yours"),
        Opt::valued(
            &["--top"],
            "N",
            Said::from("rows per table of folders")
                .and_where("scratch", " and scratch files")
                .and(" (default 10)"),
        )
        .checked("int", |text| parse_int(text).is_some()),
        Opt::json(
            Said::from("one object, schema 1 (below): space, folders, sizes, scans, shared")
                .and_where("scratch", ", scratch"),
        ),
    ];
    let name = usage_command();
    let summary = Said::from("your space and files against their limits")
        .and_where("folders", ", folders worth cleaning")
        .and_where("scratch", ", scratch files due to go");
    Command {
        usage: format!("{name} [OPTIONS]"),
        machine: Some("--json"),
        notes: vec![note(), JSON_NOTE.into()],
        summary_ko: Said::from("내 사용량과 파일 수, 경고 수준과 한도")
            .and_where("folders", ", 정리 후보 폴더")
            .and_where("scratch", ", 정리 예정 /scratch 파일"),
        judges: Judges::Risk,
        ..Command::new(name, summary, options)
    }
}

/// A temporary larger limit approved for the person.
struct Exception {
    factor: f64,
    from: i64,
    /// The limit is back then.
    until: i64,
}

/// What the person asked to have for a while, and its end once told.
struct Increase {
    bytes: i64,
    until: Option<i64>,
}

/// A person on a filesystem; a figure Prometheus does not have is none.
#[derive(Default)]
struct Space {
    place: String,
    used: f64,
    warn: Option<f64>,
    hard: Option<f64>,
    files: Option<f64>,
    file_warn: Option<f64>,
    file_hard: Option<f64>,
    increase: Option<Increase>,
    /// When an announced limit starts.
    from: Option<i64>,
    exception: Option<Exception>,
}

struct Folder {
    place: String,
    path: String,
    bytes: f64,
    unused_days: i64,
}

struct Sized {
    place: String,
    /// "" for those not listed one by one, so many of them together.
    path: String,
    folders: i64,
    bytes: f64,
    files: i64,
}

/// An entry of the shared data the person asked for.
struct Part {
    place: String,
    project: String,
    name: String,
    bytes: f64,
}

struct Storage {
    space: Vec<Space>,
    folders: Vec<Folder>,
    sizes: Vec<Sized>,
    /// When each filesystem's folders were last weighed.
    scans: Vec<(String, i64)>,
    shared: Vec<Part>,
}

/// The scratch cleanup's list of a person's files on a scratch space, or why it cannot be read.
struct Scratch {
    root: String,
    list: Result<Option<Listed>, String>,
}

/// The list of the person's; None where this cluster has no scratch space, or it is not here.
fn scratch(asked: &rules::Asked<'_>, top: usize) -> Result<Option<Scratch>, Failure> {
    let root = asked
        .part("scratch")
        .map_or("", |part| part.get("root").text());
    if root.is_empty() {
        return Ok(None);
    }
    let user = asked.user;
    let list = if !shares::answers(Path::new(root), SCRATCH_WAIT)? {
        Err("it does not answer now".to_owned())
    } else if !shares::is_dir(Path::new(root))? {
        return Ok(None);
    } else {
        match scratch_space::listed(root, user, asked.now, LIST_NAME, Some(top)) {
            Ok(list) => Ok(list),
            // The list is in the person's own directory: the counts above are for everyone.
            Err(Fault::System { error, .. }) if error.kind() == ErrorKind::PermissionDenied => Err(
                format!("it is in {user}'s own directory, which only they can read"),
            ),
            Err(error) => return Err(error.ends(usage_command())),
        }
    };
    Ok(Some(Scratch {
        root: root.to_owned(),
        list,
    }))
}

fn show(words: Vec<String>) -> Result<u8, Failure> {
    let site = Site::load();
    let (args, theme) = command().parse(&site, words)?;
    let name = usage_command();
    let top = args.text("top").map_or(Some(10), parse_int).unwrap_or(0);
    if top < 1 {
        output::say(&format!("{name}: --top takes a whole number from 1"));
        return Ok(CANNOT_RUN);
    }
    let top = usize::try_from(top).unwrap_or(usize::MAX);
    let context = Context::of(site, args.text("user"), None)?;
    let Some(prometheus) = &context.prometheus else {
        output::say(&format!("{name}: no prometheus_url"));
        return Ok(UNKNOWN);
    };
    let asked = context.asked();
    let storage = Asked {
        prometheus,
        pick: format!("user={}", quoted(&context.user)),
        site: &context.site,
    };
    let storage = storage.collect(top)?;
    let rows: Vec<Row> = vec![
        disk_report::measure(&asked)?,
        rules::scratch(&asked).or_else(|why| why.row(asked.language, "scratch-purge"))?,
    ];
    let listed = scratch(&asked, top)?;
    let mut figures = storage.figures();
    figures.insert(
        "scratch",
        listed.as_ref().map_or(Json::Null, Scratch::to_json),
    );
    let shown = Shown {
        command: name,
        user: &context.user,
        rows: &rows,
        figures,
    };
    shown.emit(args.on("json"), || {
        let title = format!("Storage of {}", context.user);
        let files = listed.map_or_else(String::new, |listed| listed.render(&theme));
        table(&rows, &theme, &title, Lines::Every)
            + &storage.render(&theme, &context.user, asked.now)
            + &files
    })
}

pub fn main(words: Vec<String>) -> ExitCode {
    run_main(usage_command(), || show(words))
}
