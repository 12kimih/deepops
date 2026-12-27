//! The functions of this crate that no command calls, for the judge beside the Python's
//! (judge/driver.py): `ct-reports-driver MODULE FUNCTION ARGUMENTS`, the arguments a JSON list.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::own_arguments;
use ct_notify::mail::{Attachment, Mail, Refusal, Reply, SendError, Smtp};
use ct_prom::Prometheus;
use ct_prom::api::At;
use ct_reports::energy_ledger::config::Split;
use ct_reports::fs_rule::{self, Host, Logins, Measure, Process, Rule};
use ct_reports::ladder::{self, Clock, Memory, Outcome, Target};
use ct_reports::site_usage::{self, Disk, Source};
use ct_reports::status_mail;
use ct_reports::usage_bill::{
    Asked, Bill, Figures, Lab, Period, Power, Used, body, model, page, run, settle, sheets,
};
use ct_reports::xlsx::{self, Cell, Sheet};
use ct_reports::{days, words};
use ct_site::Site;
use ct_site::enforcement::{Allowed, Mode};
use ct_slurm::Slurm;
use ct_slurm::acting::On;
use ct_sys::exits::{AT_RISK, CANNOT_RUN, Failure, OK};
use ct_sys::files::write_atomic;
use ct_sys::output;
use ct_text::Json;
use ct_text::json::{Style, dumps, object, parse};

const PRINTED: Style = Style {
    indent: Some(1),
    unicode: false,
    sort_keys: true,
};

fn no(what: &str) -> Failure {
    Failure::CannotRun(what.to_owned())
}

fn bill(given: &Json) -> Result<Bill, Failure> {
    Bill::read(given, "here")?.ok_or_else(|| no("no bill"))
}

fn number(value: &Json) -> f64 {
    value.as_float().unwrap_or(0.0)
}

/// Keeps a mail as a file, its parts apart, and refuses these recipients. How long a packed
/// workbook is, is the compressor's own.
/// Keeps a letter as a file, with the bills' record as it stands then; REFUSED: the recipients the
/// server refuses, or how it fails, "no" before the mail and "silent" over it.
fn keep(smtp: &Smtp, mail: &Mail, refused: &Json) -> Result<Vec<Refusal>, SendError> {
    let part = |part: &Attachment| {
        let shown = if part.kind.starts_with("application") {
            String::new()
        } else {
            String::from_utf8_lossy(&part.data).into_owned()
        };
        Json::from(vec![part.name.clone(), part.kind.clone(), shown])
    };
    let server = Json::List(vec![
        smtp.host.as_str().into(),
        i64::from(smtp.port).into(),
        smtp.user.as_str().into(),
    ]);
    let said = object([
        ("smtp", server),
        ("subject", mail.subject.as_str().into()),
        ("from", mail.sender.as_str().into()),
        ("to", mail.recipients.clone().into()),
        ("text", mail.text.as_str().into()),
        ("page", mail.page.as_str().into()),
        (
            "attachments",
            Json::List(mail.attachments.iter().map(part).collect()),
        ),
        ("id", mail.message_id.as_str().into()),
        (
            "record",
            fs::read_to_string("bills/state.json")
                .unwrap_or_default()
                .into(),
        ),
    ]);
    let style = Style {
        unicode: true,
        ..PRINTED
    };
    let path = Path::new("letter.json");
    write_atomic(path, &dumps(&said, style), 0o644)
        .map_err(|error| SendError::Lost(error.to_string()))?;
    match refused.text() {
        "no" => return Err(SendError::Lost("[Errno 111] Connection refused".to_owned())),
        "silent" => return Err(SendError::Unknown("TimeoutError: timed out".to_owned())),
        _ => {}
    }
    let refuse = |address: &Json| Refusal {
        address: address.text().to_owned(),
        reply: Reply::new(550, b"no such user"),
    };
    Ok(refused.items().iter().map(refuse).collect())
}

fn dates(given: &Json) -> Vec<jiff::civil::Date> {
    let days = given.items().iter();
    days.filter_map(|day| days::parse(day.text())).collect()
}

fn power(given: &Json) -> Option<Power> {
    let splits = [Split::Equal, Split::Users, Split::Direct];
    let named = given.get("pool_split").text();
    let lab = |lab: &Json| Lab {
        name: lab.get("lab").text().to_owned(),
        direct: number(lab.get("direct_kwh")),
        common: number(lab.get("common_kwh")),
        total: number(lab.get("total_kwh")),
        percent: number(lab.get("percent")),
    };
    Some(Power {
        labs: given.find("labs")?.items().iter().map(lab).collect(),
        pool: number(given.dig(&["pool", "total_kwh"])),
        split: splits.into_iter().find(|split| split.name() == named)?,
        by_rating: number(given.get("charged_by_rating_kwh")),
        rated_days: dates(given.get("charged_by_rating_days")),
    })
}

/// The hours of `[[person, account, CPU-hours, GPU-hours]]`.
fn used(rows: &Json) -> Used {
    let row = |row: &Json| {
        let at = |i: usize| row.items().get(i).unwrap_or(&Json::Null).clone();
        let key = (at(0).text().to_owned(), at(1).text().to_owned());
        (key, Figures::new(number(&at(2)), number(&at(3))))
    };
    Used {
        hours: rows.items().iter().map(row).collect(),
        is_grouped: false,
    }
}

fn shown(at: impl Fn(usize) -> Json) -> Result<Json, Failure> {
    let span = at(1);
    let [first, last] = [0, 1].map(|i| span.items().get(i).and_then(|day| days::parse(day.text())));
    let period = first.zip(last).map(|(first, last)| Period { first, last });
    let maintenance = Figures::new(number(at(4).get("cpu")), number(at(4).get("gpu")));
    let (now, before) = (power(&at(5)), power(&at(6)));
    let model = model(
        &bill(&at(0))?,
        period.ok_or_else(|| no("no span"))?,
        (&used(&at(2)), &used(&at(3))),
        maintenance,
        now.as_ref().map(|now| (now, before.as_ref())),
        Vec::new(),
    );
    xlsx::put(Path::new("book.xlsx"), &xlsx::bytes(&sheets(&model)))?;
    let path = Path::new("page.html");
    write_atomic(path, &page(&model, "hub <1>"), 0o644)?;
    Ok(body(&model).into())
}

fn periods(given: &[Json]) -> Json {
    let start = given.first().and_then(Json::as_int).unwrap_or(1);
    let start = i8::try_from(start).unwrap_or(1);
    let one = |day: &Json| {
        let period = Period::ended_by(days::parse(day.text())?, start);
        let before = period.before();
        let dates = [period.first, period.last, before.first, before.last];
        let dates = dates.iter().map(ToString::to_string);
        Some(Json::from(dates.chain([period.key()]).collect::<Vec<_>>()))
    };
    Json::List(given.iter().skip(1).filter_map(one).collect())
}

fn cell(value: &Json) -> Cell {
    match value {
        Json::Null => Cell::Empty,
        Json::Bool(flag) => if *flag { "True" } else { "False" }.into(),
        Json::Int(value) => Cell::Whole(*value),
        Json::Float(value) => Cell::Number(*value),
        other => other.text().into(),
    }
}

fn sheet(given: &Json) -> Sheet {
    let at = |i: usize| given.items().get(i).unwrap_or(&Json::Null);
    let row = |row: &Json| row.items().iter().map(cell).collect();
    Sheet {
        title: at(0).text().to_owned(),
        rows: at(1).items().iter().map(row).collect(),
        widths: at(2).items().iter().map(Json::repr).collect(),
    }
}

fn track(at: impl Fn(usize) -> Json) -> Json {
    let (back, held) = (at(5), at(6));
    let clock = if held == Json::Null {
        Clock::Unbroken
    } else {
        Clock::AddedUp
    };
    let seconds = |id: &str| match (clock, &back) {
        (Clock::AddedUp, _) => number(held.get(id)),
        (_, Json::Map(_)) => number(back.get(id)),
        _ => number(&back),
    };
    let ids = at(0);
    let ids = ids
        .items()
        .iter()
        .map(|id| (id.text().to_owned(), seconds(id.text())));
    let ids: BTreeMap<String, f64> = ids.collect();
    let memory = Memory {
        forget: number(&at(3)),
        stale: number(&at(4)),
    };
    let mut state = at(1);
    if let Json::Map(state) = &mut state {
        ladder::track(&ids, state, number(&at(2)), memory, clock);
    }
    state
}

fn cancel(at: impl Fn(usize) -> Json) -> Json {
    let (id, label, user) = (at(0), at(2), at(3));
    let same = at(5).as_bool().map(|same| move |_: &Json| same);
    let target = Target {
        id: id.text(),
        label: label.as_str(),
        user: user.as_str(),
        same: same.as_ref().map(|same| same as &dyn Fn(&Json) -> bool),
        on: if at(4).truthy() {
            On::Waiting
        } else {
            On::Running
        },
    };
    let mut failures = Vec::new();
    let slurm = Slurm::from_env();
    let done = ladder::cancel(&slurm, target, at(1).text(), &mut failures);
    let done = match done {
        Outcome::Cancelled => true.into(),
        Outcome::Left => false.into(),
        Outcome::Unknown => Json::Null,
    };
    Json::List(vec![done, failures.into()])
}

/// The people and processes a case has, and what was asked of them.
struct Told {
    uids: Json,
    found: Json,
    ended: Json,
    asked: Vec<Json>,
}

impl Logins for Told {
    fn uid(&self, user: &str) -> Option<i64> {
        self.uids.get(user).as_int()
    }

    fn busiest(&mut self, uid: i64, mount: &str, measure: Measure) -> Option<Process> {
        let asked = vec![
            "find".into(),
            uid.into(),
            mount.into(),
            measure.name().into(),
        ];
        self.asked.push(Json::List(asked));
        Some(Process {
            key: self.found.find("key")?.text().to_owned(),
            pid: self.found.get("pid").as_int()?,
            comm: self.found.get("comm").text().to_owned(),
        })
    }

    fn end(&mut self, key: &str, uid: i64) -> Result<bool, String> {
        self.asked
            .push(Json::List(vec!["end".into(), key.into(), uid.into()]));
        match &self.ended {
            Json::Str(why) => Err(why.clone()),
            ended => Ok(ended.truthy()),
        }
    }
}

fn act(at: impl Fn(usize) -> Json) -> Result<Json, Failure> {
    let config = at(0);
    let mode = |key: &str| Mode::read(config.get(key), key, "", Allowed::Any);
    let rule = Rule {
        minutes: config.get("fs_minutes").as_int().unwrap_or(0),
        jobs: mode("fs_cancel_jobs")?,
        logins: mode("fs_end_processes")?,
    };
    let mut told = Told {
        uids: at(6),
        found: at(7),
        ended: at(8),
        asked: Vec::new(),
    };
    let mut state = at(2);
    let (here, now) = (at(4), number(&at(3)));
    let done = {
        let prometheus = Prometheus::new(at(1).text(), Duration::from_secs(30), "");
        let slurm = Slurm::from_env();
        let mut run = fs_rule::Run {
            rule,
            prometheus: &prometheus,
            slurm: &slurm,
            logins: &mut told,
            here: here.text(),
            preview: at(5).truthy(),
            now,
        };
        match &mut state {
            Json::Map(state) => run.act(state),
            _ => return Err(no("no state")),
        }
    };
    let done = done.map_err(|error| Failure::NoAnswer(error.to_string()))?;
    Ok(object([
        ("lines", done.lines.into()),
        ("failures", done.failures.into()),
        ("state", state),
        ("asked", Json::List(told.asked)),
    ]))
}

fn site(at: impl Fn(usize) -> Json) -> Result<Json, Failure> {
    let sources = site_usage::load(at(0).items(), "here")?;
    let names: BTreeSet<String> = at(2)
        .items()
        .iter()
        .map(|name| name.text().to_owned())
        .collect();
    let when = at(3).as_float().map_or(At::Now, At::Time);
    let mut failures = Vec::new();
    let disks = site_usage::collect_disks(&sources, at(1).text(), &mut failures, when);
    let people = site_usage::collect_people(&sources, &disks, &names, &mut failures, when);
    let answers = sources
        .iter()
        .map(|source| site_usage::answers(source).into());
    let answers = Json::List(answers.collect());
    let gpus = site_usage::gpus_now(&sources, &mut failures, &|prometheus| {
        Ok(vec![Json::List(prometheus.query("idle", At::Now)?)])
    });
    let source = |source: &Source| {
        let qos = source
            .qos
            .iter()
            .map(|(theirs, ours)| (theirs.as_str(), ours.as_str().into()));
        object([
            ("name", source.name.as_str().into()),
            ("url", source.url.as_str().into()),
            ("token", source.token.as_str().into()),
            ("match", source.matching.as_str().into()),
            ("qos", Json::Map(qos.collect())),
        ])
    };
    let disk = |disk: &Disk| {
        object([
            ("source", disk.source.as_str().into()),
            ("mount", disk.mount.as_str().into()),
            ("kind", disk.kind.into()),
            ("size", disk.size.into()),
            ("used", disk.used.into()),
        ])
    };
    let one = |(name, gpus): (&String, &site_usage::Gpus)| {
        let (jobs, wanted) = gpus.waiting;
        let said = object([
            ("held", gpus.held.into()),
            ("configured", gpus.configured.map_or(Json::Null, Json::from)),
            ("util", gpus.used.map_or(Json::Null, Json::from)),
            ("outside", gpus.outside.into()),
            ("waiting", Json::List(vec![jobs.into(), wanted.into()])),
            ("down", gpus.down.into()),
            ("idle", Json::List(gpus.idle.clone())),
        ]);
        (name.clone(), said)
    };
    let mut all = ct_text::json::Map::new();
    for (name, said) in gpus.iter().map(one) {
        all.insert(name, said);
    }
    let held = |((source, mount), held): (&(String, String), &Vec<(String, f64)>)| {
        let rows = held
            .iter()
            .map(|(user, used)| Json::List(vec![user.as_str().into(), (*used).into()]));
        let rows = Json::List(rows.collect());
        Json::List(vec![source.as_str().into(), mount.as_str().into(), rows])
    };
    let message = site_usage::disk_message(
        "2026-12-13",
        &Site::load(),
        &sources,
        &disks,
        &people,
        &failures,
    );
    let message = match message {
        Ok(card) => {
            let thread = card.thread.into_iter();
            let thread =
                thread.map(|(title, blocks)| Json::List(vec![title.into(), Json::List(blocks)]));
            let head = Json::List(vec![card.text.into(), Json::List(card.blocks)]);
            Json::List(vec![head, Json::List(thread.collect())])
        }
        Err(why) => why.to_string().into(),
    };
    let fullest = site_usage::own(&sources).map(|source| {
        let mine = disks.iter().filter(|disk| disk.source == source.name);
        Json::from(site_usage::fullest(mine))
    });
    let notes = site_usage::own(&sources).map(|source| {
        let mine = disks.iter().filter(|disk| disk.source == source.name);
        Json::from(site_usage::shared_note(&mine.collect::<Vec<_>>(), &people))
    });
    let silent: Vec<String> = site_usage::silent(&failures)
        .into_iter()
        .map(str::to_owned)
        .collect();
    Ok(object([
        ("sources", Json::List(sources.iter().map(source).collect())),
        ("answers", answers),
        ("message", message),
        ("gpus", Json::Map(all)),
        ("disks", Json::List(disks.iter().map(disk).collect())),
        ("people", Json::List(people.iter().map(held).collect())),
        ("silent", silent.into()),
        ("notes", Json::List(notes.collect())),
        ("fullest", Json::List(fullest.collect())),
        ("failures", failures.clone().into()),
    ]))
}

fn each(given: &[Json], one: impl Fn(&Json) -> Json) -> Json {
    Json::List(given.iter().map(one).collect())
}

fn called(function: (&str, &str), given: &[Json]) -> Result<Json, Failure> {
    let at = |i: usize| given.get(i).cloned().unwrap_or_default();
    let flag = |i: usize| at(i).truthy();
    match function {
        ("usage_bill", "run") => {
            let asked = Asked {
                dry_run: flag(1),
                force: flag(2),
            };
            let refused = at(3);
            let mut post = |smtp: &Smtp, mail: &Mail| keep(smtp, mail, &refused);
            run(&bill(&at(0))?, asked, "hub", &mut post)?;
            Ok(0.into())
        }
        ("usage_bill", "settle") => {
            settle(&bill(&at(0))?, at(1).text())?;
            Ok(0.into())
        }
        ("usage_bill", "model") => shown(at),
        ("usage_bill", "periods") => Ok(periods(given)),
        ("usage_bill", "check") => {
            let checked = Bill::read(&at(0), "here")?;
            let mut whole = at(0);
            if let (Some(bill), Json::Map(map)) = (checked, &mut whole) {
                map.insert("energy", bill.energy.into());
            }
            Ok(whole)
        }
        ("xlsx", "write") => {
            let sheets: Vec<Sheet> = at(0).items().iter().map(sheet).collect();
            xlsx::put(Path::new("book.xlsx"), &xlsx::bytes(&sheets))?;
            Ok(Json::Null)
        }
        ("xlsx", "columns") => {
            let one = |index: &Json| usize::try_from(index.as_int().unwrap_or(0)).unwrap_or(0);
            let letters = given.iter().map(|index| xlsx::column(one(index)));
            Ok(letters.collect::<Vec<_>>().into())
        }
        ("ladder", "track") => Ok(track(at)),
        ("ladder", "due") => {
            let since = number(at(0).get("since"));
            Ok(ladder::is_due(since, number(&at(1)), number(&at(2))).into())
        }
        ("ladder", "cancel") => Ok(cancel(at)),
        ("fs_rule", "act") => act(at),
        ("fs_rule", "busiest") => {
            let measure = match at(2).text() {
                "bytes" => Measure::Bytes,
                _ => Measure::Metadata,
            };
            let mut host = Host {
                proc_root: Path::new("/proc"),
            };
            let found = host.busiest(at(0).as_int().unwrap_or(0), at(1).text(), measure);
            Ok(found.map_or(Json::Null, |found| {
                Json::List(vec![found.key.into(), found.pid.into(), found.comm.into()])
            }))
        }
        ("status_mail", "sizes") => Ok(each(given, |of| status_mail::size(number(of)).into())),
        ("site_usage", "read") => site(at),
        ("site_usage", "disks") => Ok(each(given, |of| site_usage::disk_of(of.text()).into())),
        ("site_usage", "shares") => Ok(each(given, |of| {
            let part = |i: usize| of.items().get(i).map_or(0.0, number);
            site_usage::share(part(0), part(1)).into()
        })),
        _ => Err(no("no such function")),
    }
}

fn main() -> ExitCode {
    let arguments = own_arguments();
    let [module, function, given] = arguments.as_slice() else {
        output::say("usage: ct-reports-driver MODULE FUNCTION ARGUMENTS");
        return ExitCode::from(CANNOT_RUN);
    };
    let said = parse(given)
        .map_err(|error| no(&error.to_string()))
        .and_then(|given| called((module, function), given.items()))
        .and_then(|said| output::write(&(dumps(&said, PRINTED) + "\n")));
    // As slurm-usage-report ends, which calls the bill: a line and 1.
    ExitCode::from(match said {
        Ok(()) => OK,
        Err(failure) => {
            output::say(&format!("{module}: {}", words::of(&failure)));
            AT_RISK
        }
    })
}
