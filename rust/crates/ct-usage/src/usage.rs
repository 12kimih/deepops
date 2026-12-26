//! `usage`: where a person stands against every rule, with the numbers the enforcers use; and
//! what its subcommands share, from who is asked about to how the rules are drawn.

use std::process::ExitCode;
use std::time::Duration;

use ct_cli::{Command, Group, Opt, Said, Subcommand, run_main};
use ct_prom::Prometheus;
use ct_site::{Site, rules as facts};
use ct_slurm::Slurm;
use ct_slurm::read::Once;
use ct_sys::exits::{Failure, Judges};
use ct_sys::{accounts, output, signals, time};
use ct_term::grid::{Cell, Column, Grid};
use ct_term::palette::Role;
use ct_term::theme::{Piece, Style, Theme, piece};
use ct_text::i18n::Language;
use ct_text::json::{Map, Style as Written, dumps};
use nix::unistd::getuid;

use crate::rules::{self, Asked, Measured, Row, State};
use crate::{action_usage, disk_usage, gpu_usage, io_load, login_usage, submit_usage};

/// The language of the commands people run, Slurm's own.
pub const LANGUAGE: Language = Language::English;
/// How long Prometheus may take where a command does not say.
const TIMEOUT: Duration = Duration::from_secs(30);

/// The --json every subcommand documents in its --help.
pub const JSON_NOTE: &str = "\
--json: one object, schema 1: schema (1), command (usage, usage storage, ...), user, at
(Unix time), status (the exit status below), rules (one object per rule shown:
rule, title, mine, limit, state, when, check, detail, parts: each place a rule is
measured at, as name, mine, limit, state, when) and the subcommand's own figures
under its own keys. A key is only ever added within a schema.";

const GROUP: Group = Group {
    name: "usage",
    own: Subcommand {
        word: "",
        command,
        main: overview,
    },
    subs: SUBS,
};

#[rustfmt::skip]
const SUBS: &[Subcommand] = &[
    Subcommand { word: "gpu", command: gpu_usage::command, main: gpu_usage::main },
    Subcommand { word: "storage", command: disk_usage::command, main: disk_usage::main },
    Subcommand { word: "io", command: io_load::command, main: io_load::main },
    Subcommand { word: "submit", command: submit_usage::command, main: submit_usage::main },
    Subcommand { word: "login-node", command: login_usage::command, main: login_usage::main },
    Subcommand { word: "actions", command: action_usage::command, main: action_usage::main },
];

fn subcommands_note() -> Said {
    let first = Said::from("Subcommands (each with its own -h):");
    SUBS.iter().fold(first, |note, sub| {
        note.and(&format!("\n  {:<11} ", sub.word))
            .then((sub.command)().summary)
    })
}

/// The states, as this cluster acts: a notice is among what a rule does only where the cluster
/// tells people; without a readable rules file it is said as on one that does.
fn states_note() -> Said {
    let told = facts::load(&facts::path()).map_or(true, |rules| rules::tells(&rules));
    let notice = if told { "a notice, " } else { "" };
    Said::from(format!(
        "States: ok; warn: past a warning level; act: the rule acts on you now or at the time\n\
         shown ({notice}a cancel, a hold, a removal); ?: its source did not answer (Slurm,\n\
         Prometheus"
    ))
    .and_where("scratch", ", the scratch space")
    .and("). A rule this cluster does not run is left out\n(--json lists it, state off).")
}

pub fn command() -> Command {
    let options = vec![
        Opt::user("NAME", "someone else's figures instead of yours"),
        Opt::all("every rule on a line of its own, those with nothing of yours too"),
        Opt::json("one object, schema 1 (below)"),
    ];
    Command {
        usage: "usage [gpu|storage|io|submit|login-node|actions] [OPTIONS]".to_owned(),
        machine: Some("--json"),
        notes: vec![subcommands_note(), states_note(), JSON_NOTE.into()],
        summary_ko: "모든 규칙과 한도별 내 현황".into(),
        judges: Judges::Risk,
        ..Command::new(
            "usage",
            "where you stand against every rule that warns, limits or cancels",
            options,
        )
    }
}

/// Who a command is asked about, and the sources it reads.
pub struct Context {
    pub user: String,
    pub uid: u32,
    pub site: Site,
    pub rules: Map,
    pub prometheus: Option<Prometheus>,
    pub slurm: Slurm,
}

impl Context {
    /// Of the person named (-u), or the caller. Another name must resolve: the caller's own
    /// number stands in for the caller alone, where the directory does not answer.
    pub fn of(site: Site, asked: Option<&str>, timeout: Option<Duration>) -> Result<Self, Failure> {
        let asked = asked.filter(|name| !name.is_empty());
        let user = asked.map_or_else(accounts::me, str::to_owned);
        let uid = match accounts::by_name(&user) {
            Some(account) => account.uid,
            None if user == accounts::me() => getuid(),
            None => {
                return Err(Failure::CannotRun(format!(
                    "no account {user}: -u takes a login that resolves on this host"
                )));
            }
        };
        let rules = facts::load(&facts::path())?;
        let own = rules.get("prometheus_url").map_or("", ct_text::Json::text);
        let url = if own.is_empty() {
            site.get("prometheus_url").text()
        } else {
            own
        };
        let prometheus =
            (!url.is_empty()).then(|| Prometheus::new(url, timeout.unwrap_or(TIMEOUT), ""));
        Ok(Context {
            user,
            uid: uid.as_raw(),
            site,
            rules,
            prometheus,
            slurm: Slurm::from_env(),
        })
    }

    /// What the rules are measured by, now.
    pub fn asked(&self) -> Asked<'_> {
        Asked {
            language: LANGUAGE,
            user: &self.user,
            uid: self.uid,
            site: &self.site,
            rules: &self.rules,
            prometheus: self.prometheus.as_ref(),
            slurm: Once::of(&self.slurm),
            now: time::now(),
        }
    }
}

fn state_role(state: State) -> Role {
    match state {
        State::Ok => Role::Text,
        State::Warn | State::Unknown => Role::Warn,
        State::Act => Role::Crit,
        State::Elsewhere | State::Off => Role::Muted,
    }
}

/// How the rows stand together, the pressing first: what a reader looks for before any row.
fn tally(rows: &[&Row]) -> Vec<Piece> {
    let said = [
        (State::Act, "acting on you now"),
        (State::Warn, "near a limit"),
        (State::Unknown, "unknown"),
    ];
    let count = |(state, words): (State, &str)| {
        let n = rows.iter().filter(|row| row.state == state).count();
        (n > 0).then(|| piece(format!("{n} {words}"), state_role(state)))
    };
    let counts: Vec<Piece> = said.into_iter().filter_map(count).collect();
    if counts.is_empty() {
        vec![piece("all ok", Role::Ok)]
    } else {
        counts
    }
}

/// The last column: the state, and what follows wherever something does. A rule in no risk
/// shows what follows alone (at a full quota the next job waits).
fn state_cell(state: State, when: &str) -> Cell {
    let (text, role) = match (state, when) {
        (State::Ok | State::Elsewhere, "") => (state.name().to_owned(), state_role(state)),
        (State::Ok | State::Elsewhere, when) => (when.to_owned(), Role::Text),
        (_, "") => (state.name().to_owned(), state_role(state)),
        (_, when) => (format!("{}: {when}", state.name()), state_role(state)),
    };
    vec![piece(text, role)]
}

/// Which rules a table gives a line of its own.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Lines {
    Every,
    /// Those with something of the person's; the rest are named in one line under the table.
    Theirs,
}

/// The rows as a table under its title, by what the rules are about. A rule this cluster does
/// not run is left out, and a table of none says so.
pub fn table(rows: &[Row], theme: &Theme, title: &str, lines: Lines) -> String {
    let shown: Vec<&Row> = rows.iter().filter(|row| row.state != State::Off).collect();
    if shown.is_empty() {
        let none = format!("{title}: no rule of these runs on this cluster");
        return theme.note(&[(none, Style::Plain)], 0, 2) + "\n";
    }
    let folds = |row: &&Row| lines == Lines::Theirs && row.is_quiet(LANGUAGE);
    let (folded, listed): (Vec<&Row>, Vec<&Row>) = shown.iter().copied().partition(folds);
    // Every column is free text: it wraps to fit the width.
    let columns = ["RULE", "NOW", "LIMIT", "STATE"].map(|header| Column::left(header).wrapping());
    let mut grid = Grid::new(theme, columns.to_vec());
    let groups = rules::grouped(&listed);
    for (group, found) in &groups {
        if groups.len() > 1 {
            grid.divider(group, Role::Acc);
        }
        for row in found {
            let line = |name: String, mine: &str, limit: &str, state: State, when: &str| {
                vec![
                    vec![piece(name, Role::Text)],
                    vec![piece(mine, Role::Text)],
                    vec![piece(limit, Role::Muted)],
                    state_cell(state, when),
                ]
            };
            let several = row.parts.len() > 1;
            if row.parts.is_empty() {
                grid.row(line(
                    row.title.clone(),
                    &row.mine,
                    &row.limit,
                    row.state,
                    &row.when,
                ));
            }
            if several {
                grid.row(vec![vec![piece(&row.title, Role::Text)]]);
            }
            for part in &row.parts {
                let name = if several {
                    format!("  {}", part.name)
                } else {
                    format!("{} ({})", row.title, part.name)
                };
                grid.row(line(name, &part.mine, &part.limit, part.state, &part.when));
            }
        }
    }
    let mut out = grid.render(title, &tally(&shown)) + "\n";
    if !folded.is_empty() {
        let names: Vec<&str> = rules::grouped(&folded)
            .into_iter()
            .flat_map(|(_, found)| found)
            .map(|row| row.title.as_str())
            .collect();
        let note = [
            piece("Nothing of yours under the other rules: ", Role::Part),
            piece(names.join(", "), Role::Muted),
            piece(" (--all lists them).", Role::Muted),
        ];
        out += &(theme.note(&note, 2, 2) + "\n");
    }
    out
}

/// The lines under every rule's table: the command that shows more of each rule at risk or
/// unknown, then every subcommand.
fn more(rows: &[Row], theme: &Theme) -> String {
    let presses =
        |row: &&Row| (row.state.is_risk() || row.state == State::Unknown) && row.check != "usage";
    let mut pressing: Vec<(&str, Vec<&str>)> = Vec::new();
    for row in rows.iter().filter(presses) {
        match pressing.iter_mut().find(|(check, _)| *check == row.check) {
            Some((_, titles)) => titles.push(&row.title),
            None => pressing.push((row.check, vec![&row.title])),
        }
    }
    let line = |head: String, text: String| {
        theme.note(&[piece(head, Role::Part), piece(text, Role::Sub)], 2, 2) + "\n"
    };
    let mut out: String = pressing
        .into_iter()
        .map(|(check, titles)| {
            line(
                format!("{check}: "),
                format!("more on {}", titles.join(", ")),
            )
        })
        .collect();
    let names: Vec<&str> = SUBS.iter().map(|sub| sub.word).collect();
    out += &line(
        "Details: ".to_owned(),
        format!("usage {}", names.join(", ")),
    );
    out
}

/// What a command shows of a person: its rules and the figures of its own.
pub struct Shown<'a> {
    pub command: &'a str,
    pub user: &'a str,
    pub rows: &'a [Row],
    /// The command's own keys of --json.
    pub figures: Map,
}

impl Shown<'_> {
    /// Prints the --json document, or the text; the exit status of the rules.
    pub fn emit(self, json: bool, text: impl FnOnce() -> String) -> Result<u8, Failure> {
        let status = rules::exit_status(self.rows);
        let written = if json {
            let style = Written {
                indent: Some(2),
                unicode: true,
                ..Written::default()
            };
            let now = time::seconds_now();
            let document = rules::document(self.command, self.user, self.rows, now, self.figures);
            dumps(&document, style) + "\n"
        } else {
            text()
        };
        output::write(&written)?;
        Ok(status)
    }
}

fn overview(words: Vec<String>) -> ExitCode {
    run_main("usage", || {
        let site = Site::load();
        let (args, theme) = command().parse(&site, words)?;
        let context = Context::of(site, args.text("user"), None)?;
        let rows = rules::overview(&context.asked(), Measured::Here);
        signals::check()?;
        let lines = if args.on("all") {
            Lines::Every
        } else {
            Lines::Theirs
        };
        let shown = Shown {
            command: "usage",
            user: &context.user,
            rows: &rows,
            figures: Map::new(),
        };
        shown.emit(args.on("json"), || {
            let title = format!("Usage of {}", context.user);
            table(&rows, &theme, &title, lines) + &more(&rows, &theme)
        })
    })
}

pub fn main(words: Vec<String>) -> ExitCode {
    GROUP.main(words)
}
