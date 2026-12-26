//! slack-apps: each of the cluster's Slack apps kept as the manifest the deploy writes for it.
//!
//! For each app the run reads Slack's copy of the manifest and, where it differs, replaces it and
//! says what changed; an app the manager app does not manage yet is connected to it first. New
//! scopes take effect only once the app is installed anew, which the run says. The daily timer and
//! each deploy run it, so that an app edited by hand comes back within a day.

mod app;
mod drift;

use std::collections::BTreeMap;
use std::fs;
use std::io::{self, Read as _};
use std::path::PathBuf;
use std::process::ExitCode;

use ct_cli::plain::{Arg, Parser};
use ct_prom::textfile::{self, Series};
use ct_site::config::{self, Error as ConfigError, Keys, Kind};
use ct_sys::exits::{CANNOT_RUN, Failure, OK, UNKNOWN, reason};
use ct_sys::{files, output, time};
use ct_text::json::{Style, dumps};
use ct_text::text::{repr, strip};
use ct_text::{Json, json};

use self::app::{App, Pending, apps, is_app_id, is_name};
use self::drift::drift;
use crate::slack::{Error, Setup, Slack};

const NOT_MANAGED: &str = "app_not_owned_by_manager_app";
/// The metric's words for an app Slack did not answer about, and one whose ID is not known.
const NO_ANSWER: &str = "no_answer";
const NO_APP_ID: &str = "no_app_id";
/// Where a manifest keeps its scopes.
const SCOPES_PATH: &str = "oauth_config.scopes";
const REINSTALL: &str = "[WARNING] Its scopes changed: reinstall the app from its OAuth & \
                         Permissions page so its token has them.";
const TOKEN_HELP: &str = "slack_manager_token is the manager app's user token \
                          (app_configurations:read and :write), of a person who owns this app";
/// The most characters of an error's code a metric has.
const PROBLEM: usize = 64;

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("manager_token_file", Kind::Text),
        ("bot_token_file", Kind::Text),
        ("apps_dir", Kind::Text),
        ("textfile", Kind::Text),
        ("kept", Kind::Text),
    ],
    optional: &[],
    retired: &[],
};

struct Config {
    manager_token_file: String,
    /// "" for none.
    bot_token_file: String,
    apps: PathBuf,
    textfile: PathBuf,
    /// The metrics' copy on disk.
    kept: Option<PathBuf>,
}

impl Config {
    fn load(path: &str) -> Result<Self, ConfigError> {
        let config = Json::Map(config::require(path, KEYS)?);
        let text = |key: &str| config.get(key).text().to_owned();
        let needed = ["manager_token_file", "apps_dir", "textfile"].map(|key| (key, false));
        let optional = ["bot_token_file", "kept"].map(|key| (key, true));
        for (key, may_be_empty) in needed.into_iter().chain(optional) {
            let file = text(key);
            let left_out = may_be_empty && file.is_empty();
            if !file.starts_with('/') && !left_out {
                return Err(ConfigError::Wrong {
                    path: path.to_owned(),
                    what: format!("{key}: {} is no absolute path", repr(&file)),
                });
            }
        }
        Ok(Config {
            manager_token_file: text("manager_token_file"),
            bot_token_file: text("bot_token_file"),
            apps: text("apps_dir").into(),
            textfile: text("textfile").into(),
            kept: Some(text("kept"))
                .filter(|kept| !kept.is_empty())
                .map(PathBuf::from),
        })
    }
}

/// Why an app could not be kept.
enum Unkept {
    /// The metric's word for why, and the line a person reads.
    Problem { word: String, why: String },
    /// The run ends.
    Ended(Failure),
}

impl From<Error> for Unkept {
    fn from(error: Error) -> Self {
        let word = match (&error, error.code()) {
            (Error::Host(_), _) => String::new(),
            (_, None | Some("")) => NO_ANSWER.to_owned(),
            (_, Some(code)) => {
                let known = |c: char| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_';
                let code = code.to_lowercase();
                let code = code.chars().map(|c| if known(c) { c } else { '_' });
                code.take(PROBLEM).collect()
            }
        };
        match error {
            Error::Host(failure) => Unkept::Ended(failure),
            error => Unkept::Problem {
                word,
                why: format!("{error}. {TOKEN_HELP}"),
            },
        }
    }
}

impl Unkept {
    fn no_id(why: &str) -> Self {
        Unkept::Problem {
            word: NO_APP_ID.to_owned(),
            why: format!("its ID is not known ({why})"),
        }
    }
}

/// What keeping an app as its manifest did, or in a check would do.
#[derive(Default)]
struct Outcome {
    id: String,
    /// The settings that differed.
    drift: Vec<String>,
    connected: bool,
    scopes_changed: bool,
    /// The metric's word for why it could not be kept, and the line on it.
    problem: Option<(String, String)>,
}

struct Tokens {
    manager: Slack,
    bot: Option<Slack>,
}

impl Tokens {
    /// The app's ID: its own, or that of the bot token's app.
    fn id_of(&mut self, app: &App) -> Result<String, Unkept> {
        if !app.id.is_empty() {
            return Ok(app.id.clone());
        }
        let Some(bot) = &mut self.bot else {
            return Err(Unkept::no_id("no bot token to find it from"));
        };
        let found = bot.call("auth.test", &[]).and_then(|me| {
            let id = me.get("bot_id").text();
            bot.call("bots.info", &[("bot", id)])
        });
        let found = found.map_err(|error| match error {
            Error::Host(failure) => Unkept::Ended(failure),
            error => Unkept::no_id(&error.to_string()),
        })?;
        let id = found.dig(&["bot", "app_id"]).text();
        if !is_app_id(id) {
            return Err(Unkept::no_id("the bot token's bot names no app"));
        }
        Ok(id.to_owned())
    }

    fn keep(&mut self, app: &App, check: bool, out: &mut Outcome) -> Result<(), Unkept> {
        const EXPORT: &str = "apps.manifest.export";
        out.id = self.id_of(app)?;
        let id = [("app_id", out.id.as_str())];
        let theirs = match self.manager.call(EXPORT, &id) {
            Err(error) if error.code() == Some(NOT_MANAGED) => {
                out.connected = true;
                if check {
                    // The real run connects it; its whole manifest shows meanwhile.
                    Json::Null
                } else {
                    self.manager.call("apps.connectManager", &id)?;
                    self.manager.call(EXPORT, &id)?
                }
            }
            theirs => theirs?,
        };
        let theirs = theirs.get("manifest");
        let nothing = Json::Map(json::Map::new());
        let theirs = if theirs.truthy() { theirs } else { &nothing };
        out.drift = drift(&app.manifest, theirs, "");
        if !out.drift.is_empty() && !check {
            let manifest = dumps(&app.manifest, Style::default());
            let update = [("app_id", out.id.as_str()), ("manifest", &manifest)];
            self.manager.call("apps.manifest.update", &update)?;
            out.scopes_changed = out.drift.iter().any(|path| path.starts_with(SCOPES_PATH));
        }
        Ok(())
    }
}

/// What the run says of one app.
fn said(app: &App, outcome: &Outcome, check: bool) -> String {
    let name = match outcome.id.as_str() {
        "" => format!("The {} app", app.label),
        id => format!("The {} app ({id})", app.label),
    };
    if let Some((_, why)) = &outcome.problem {
        return format!("{name} could not be kept as its manifest: {why}");
    }
    if outcome.drift.is_empty() {
        return format!("{name} is its manifest.");
    }
    let (connected, takes) = if check {
        ("would be", "would take")
    } else {
        ("was", "now has")
    };
    let first = if outcome.connected {
        format!("{connected} connected to the manager app and ")
    } else {
        String::new()
    };
    let drift = outcome.drift.join(", ");
    let line = format!("{name} {first}{takes} its manifest's {drift}.");
    if outcome.scopes_changed {
        format!("{line} {REINSTALL}")
    } else {
        line
    }
}

fn metrics(outcomes: &BTreeMap<String, Outcome>, now: i64) -> String {
    let last = Series::new("slack_apps_last_success_timestamp_seconds", &[]);
    let mut values = BTreeMap::from([(last, now.to_string())]);
    for (name, outcome) in outcomes {
        let app = ("app", name.as_str());
        let kept = i32::from(outcome.problem.is_none());
        values.insert(Series::new("slack_app_kept", &[app]), kept.to_string());
        let drift = outcome.drift.len().to_string();
        values.insert(Series::new("slack_app_drift_settings", &[app]), drift);
        if let Some((problem, _)) = &outcome.problem {
            let labels = [app, ("problem", problem.as_str())];
            values.insert(Series::new("slack_app_problem", &labels), "1".to_owned());
        }
    }
    textfile::render(&values)
}

fn client(token_file: &str) -> Result<Slack, Failure> {
    let token = fs::read_to_string(token_file).map_err(|error| {
        Failure::CannotRun(format!("{token_file}: cannot be read: {}", reason(&error)))
    })?;
    Ok(Slack::new(strip(&token), Setup::default()))
}

/// How a run is asked to go.
struct Asked {
    /// Read Slack and change nothing.
    check: bool,
    /// Fail when Slack refused an app: the deploy's.
    strict: bool,
}

fn keep_all(config: &Config, asked: &Asked, pending: Option<&Pending<'_>>) -> Result<u8, Failure> {
    let declared = apps(&config.apps, pending)?;
    let mut tokens = Tokens {
        manager: client(&config.manager_token_file)?,
        bot: match config.bot_token_file.as_str() {
            "" => None,
            file => Some(client(file)?),
        },
    };
    let mut outcomes = BTreeMap::new();
    for (name, app) in &declared {
        let mut outcome = Outcome::default();
        match tokens.keep(app, asked.check, &mut outcome) {
            Ok(()) => {}
            Err(Unkept::Problem { word, why }) => outcome.problem = Some((word, why)),
            Err(Unkept::Ended(failure)) => return Err(failure),
        }
        outcomes.insert(name.clone(), outcome);
    }
    for (app, outcome) in declared.values().zip(outcomes.values()) {
        let line = said(app, outcome, asked.check);
        if outcome.problem.is_some() {
            output::say(&line);
        } else {
            output::write(&(line + "\n"))?;
        }
    }
    if !asked.check {
        let text = metrics(&outcomes, time::seconds_now());
        files::write_textfile(&config.textfile, &text, config.kept.as_deref())?;
    }
    let mut problems = outcomes
        .values()
        .filter_map(|o| o.problem.as_ref())
        .peekable();
    let refused = problems.peek().is_some();
    // Not answered passes: the unit runs again, the deploy fails.
    if problems.any(|(word, _)| word == NO_ANSWER) {
        return Ok(UNKNOWN);
    }
    Ok(if asked.strict && refused {
        CANNOT_RUN
    } else {
        OK
    })
}

fn parser() -> Parser {
    Parser::new(
        "slack-apps",
        "slack_apps: each of the cluster's Slack apps kept as the manifest the deploy writes for it.",
        vec![
            Arg::word("config"),
            Arg::flag(&["--check"]).help("read Slack, change nothing, write no metrics"),
            Arg::flag(&["--strict"]).help("exit non-zero when Slack refused an app"),
            Arg::option(&["--pending"])
                .metavar("NAME")
                .help("read the app NAME's file from standard input"),
        ],
    )
}

fn run(words: &[String]) -> Result<u8, Failure> {
    let parser = parser();
    let given = parser.parse(words)?;
    let pending = given.text("pending");
    if let Some(name) = pending.filter(|name| !is_name(name)) {
        return Err(parser.refuse(&format!("--pending {} is no app name", repr(name))));
    }
    let config = Config::load(given.text("config").unwrap_or_default())?;
    let asked = Asked {
        check: given.on("check"),
        strict: given.on("strict"),
    };
    let Some(name) = pending else {
        return keep_all(&config, &asked, None);
    };
    let mut text = String::new();
    let read = io::stdin().read_to_string(&mut text);
    read.map_err(|error| Failure::File { path: None, error })?;
    keep_all(&config, &asked, Some(&Pending { name, text }))
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "as every program's main takes them"
)]
pub(crate) fn main(words: Vec<String>) -> ExitCode {
    ct_cli::run_main("slack-apps", || run(&words))
}
