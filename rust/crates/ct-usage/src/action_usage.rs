//! `usage actions`: what the cluster's rules did to a person lately, how often and when last.
//!
//! With --brief the lines a login prints: nothing when no rule acted, and nothing either when
//! anything fails or Prometheus is slow, so a login never waits on it or fails for it.

use std::process::ExitCode;
use std::time::Duration;

use ct_cli::{Args, Command, Opt, run_main};
use ct_notify::actions::{COUNT, LAST, WINDOW};
use ct_prom::api::{At, Error, Prometheus, value};
use ct_site::Site;
use ct_site::rules::{Rule, by_id};
use ct_sys::exits::{Failure, OK};
use ct_sys::time::OtherDay;
use ct_sys::{output, time};
use ct_term::grid::{Column, Grid};
use ct_term::palette::Role;
use ct_term::theme::{Theme, piece};
use ct_text::Json;
use ct_text::i18n::say;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::number::truncate;
use indexmap::IndexMap;

use crate::io_report::quoted;
use crate::rules;
use crate::usage::{Context, JSON_NOTE, LANGUAGE};

const NAME: &str = "usage actions";
const BRIEF_TIMEOUT: Duration = Duration::from_secs(1);

pub fn command() -> Command {
    let options = vec![
        Opt::user("NAME", "someone else's instead of yours"),
        Opt::new(
            &["--brief"],
            "the rules that acted alone, nothing when none did or Prometheus is slow: the lines a login prints",
        ),
        Opt::json(
            "one object, schema 1 (below), with window_days and actions: rule, title, count, last, check",
        ),
    ];
    Command {
        usage: "usage actions [OPTIONS]".to_owned(),
        machine: Some("--json"),
        notes: vec![JSON_NOTE.into()],
        summary_ko: "최근 규칙이 내게 한 자동 조치".into(),
        ..Command::new(
            NAME,
            "what the cluster's rules did to you lately: each rule, how many times, when last",
            options,
        )
    }
}

/// What a rule did to a person within the window.
struct Acted {
    rule: String,
    times: i64,
    last: f64,
}

impl Acted {
    fn title(&self) -> &str {
        by_id(&self.rule).map_or(&self.rule, |rule| say(LANGUAGE, rule.title))
    }
}

/// What a person's record holds; None where nothing keeps one.
struct Record {
    /// In seconds.
    window: i64,
    /// The latest first.
    actions: Vec<Acted>,
}

impl Record {
    fn read(prometheus: &Prometheus, user: &str, now: f64) -> Result<Option<Self>, Error> {
        let windows = prometheus.query(&format!("max({WINDOW})"), At::Now)?;
        let window = windows.iter().filter_map(value).fold(0.0, f64::max);
        if window == 0.0 {
            return Ok(None);
        }
        let by_rule = |expression: String| {
            let samples = prometheus.query(&expression, At::Now)?;
            let each = samples.iter().filter_map(|sample| {
                let rule = sample.dig(&["metric", "rule"]).text().to_owned();
                Some((rule, value(sample)?))
            });
            Ok::<IndexMap<String, f64>, Error>(each.collect())
        };
        let user = quoted(user);
        let counts = by_rule(format!("sum by (rule) ({COUNT}{{user={user}}})"))?;
        let lasts = by_rule(format!("max by (rule) ({LAST}{{user={user}}})"))?;
        let mut actions: Vec<Acted> = counts
            .into_iter()
            .map(|(rule, times)| Acted {
                last: lasts.get(&rule).copied().unwrap_or(0.0),
                times: truncate(times),
                rule,
            })
            .filter(|acted| acted.times > 0 && acted.last >= now - window)
            .collect();
        actions.sort_by(|one, other| {
            let by_last = other.last.total_cmp(&one.last);
            by_last.then_with(|| one.rule.cmp(&other.rule))
        });
        Ok(Some(Record {
            window: truncate(window),
            actions,
        }))
    }

    fn days(&self) -> i64 {
        self.window.div_euclid(86_400)
    }

    fn grid(&self, theme: &Theme, now: f64, title: &str, tally: &str) -> String {
        let columns = vec![
            Column::left("RULE").wrapping(),
            Column::right("TIMES"),
            Column::left("LAST"),
        ];
        let mut grid = Grid::new(theme, columns);
        let today = time::local(truncate(now));
        for acted in &self.actions {
            let last = time::moment(time::local(truncate(acted.last)), today, OtherDay::Date);
            grid.row(vec![
                vec![piece(acted.title(), Role::Text)],
                vec![piece(acted.times.to_string(), Role::Warn)],
                vec![piece(last, Role::Text)],
            ]);
        }
        grid.render(title, &[piece(tally, Role::Sub)])
    }

    fn brief(&self, theme: &Theme, now: f64) -> String {
        if self.actions.is_empty() {
            return String::new();
        }
        let title = format!("Automatic actions on you, last {} days", self.days());
        self.grid(theme, now, &title, NAME) + "\n"
    }
}

/// The page of a rule in the user docs, "" where the site publishes none.
fn doc_link(site: &Site, rule: &Rule) -> String {
    let base = site.get("docs_url").text();
    if base.is_empty() {
        return String::new();
    }
    format!("{}/{}", base.trim_end_matches('/'), rule.anchor)
}

fn text(record: Option<&Record>, context: &Context, theme: &Theme, now: f64) -> String {
    let user = &context.user;
    let said = match record {
        None => {
            "no record of what the rules did is kept on this cluster yet (its usage report keeps it)"
                .to_owned()
        }
        Some(record) if record.actions.is_empty() => {
            format!("no rule acted on {user} in the last {} days", record.days())
        }
        Some(record) => {
            let title = format!("Automatic actions on {user}, last {} days", record.days());
            let mut lines = vec![record.grid(theme, now, &title, "the latest first")];
            // What each rule is, where the site publishes it.
            for acted in &record.actions {
                let link = by_id(&acted.rule).map_or_else(String::new, |rule| doc_link(&context.site, rule));
                if !link.is_empty() {
                    let title = piece(format!("{}: ", acted.title()), Role::Part);
                    lines.push(theme.note(&[title, piece(link, Role::Sub)], 2, 2));
                }
            }
            return lines.join("\n") + "\n";
        }
    };
    theme.note(&[piece(said, Role::Text)], 0, 2) + "\n"
}

fn document(record: Option<&Record>, user: &str, now: f64) -> Json {
    let actions = record.map_or(&[][..], |record| &record.actions);
    let action = |acted: &Acted| {
        object([
            ("rule", acted.rule.as_str().into()),
            ("title", acted.title().into()),
            ("count", acted.times.into()),
            ("last", truncate(acted.last).into()),
            (
                "check",
                by_id(&acted.rule).map_or("", |rule| rule.check).into(),
            ),
        ])
    };
    let mut figures = Map::new();
    figures.insert("window_days", record.map_or(0, Record::days).into());
    figures.insert("actions", Json::List(actions.iter().map(action).collect()));
    rules::document(NAME, user, &[], truncate(now), figures)
}

/// The lines of a login; any failure is none.
fn brief(site: Site, args: &Args, theme: &Theme) -> Option<String> {
    let context = Context::of(site, args.text("user"), Some(BRIEF_TIMEOUT)).ok()?;
    let now = time::now();
    let record = Record::read(context.prometheus.as_ref()?, &context.user, now).ok()??;
    Some(record.brief(theme, now))
}

fn show(site: Site, args: &Args, theme: &Theme) -> Result<u8, Failure> {
    let context = Context::of(site, args.text("user"), None)?;
    let Some(prometheus) = &context.prometheus else {
        return Err(Failure::CannotRun(
            "no Prometheus is configured here (prometheus_url): the actions are kept there"
                .to_owned(),
        ));
    };
    let now = time::now();
    let record = Record::read(prometheus, &context.user, now)?;
    if args.on("json") {
        let style = Style {
            indent: Some(2),
            unicode: true,
            ..Style::default()
        };
        let document = document(record.as_ref(), &context.user, now);
        output::write(&(dumps(&document, style) + "\n"))?;
    } else {
        output::write(&text(record.as_ref(), &context, theme, now))?;
    }
    Ok(OK)
}

pub fn main(words: Vec<String>) -> ExitCode {
    run_main(NAME, || {
        let site = Site::load();
        let (args, theme) = command().parse(&site, words)?;
        if args.on("brief") {
            output::write(&brief(site, &args, &theme).unwrap_or_default())?;
            return Ok(OK);
        }
        show(site, &args, &theme)
    })
}
