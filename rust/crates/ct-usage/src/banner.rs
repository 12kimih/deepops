//! The text a login prints: a title, the commands people should know, and where to find things,
//! in the one palette of every command.
//!
//! It is drawn as a host is configured, for each width of terminal it differs in, so a login only
//! prints it: a file of the login shell (/etc/profile.d) prints the one that fits, for no other
//! part of a login knows how wide the terminal is. There each text stands in a quoted
//! here-document, so a title that holds $ or a backquote is printed as written and never run. A
//! longer text goes on under its own column. A link is never broken: one longer than the room runs
//! past.

use std::process::ExitCode;

use ct_cli::{Command, run_main};
use ct_site::Site;
use ct_site::config::{self, Keys, Kind};
use ct_sys::exits::{Failure, OK};
use ct_sys::output;
use ct_term::measure::{balanced, width};
use ct_term::palette::{Flavour, Role};
use ct_term::theme::{Depth, Style, Theme};
use ct_text::Json;
use ct_text::chars::is_printable;
use ct_text::json::{Map, Style as Written, dumps};
use ct_text::text::repr;

/// The width a terminal opens at: a login that cannot tell its own.
const COLUMNS: usize = 80;
/// The narrowest terminal drawn for, and how far apart the widths are.
const NARROW: usize = 40;
const STEP: usize = 10;
/// The least a row's text gets beside a long name.
const ROOM: usize = 20;
const SETTINGS: Keys<'static> = Keys {
    needed: &[("title", Kind::Text)],
    optional: &[
        ("commands", Kind::List),
        ("links", Kind::List),
        ("flavour", Kind::Text),
        ("color", Kind::Flag),
    ],
    retired: &[],
};
/// The commands a row may name by their name alone: each says what its own definition says.
const COMMANDS: &[fn() -> Command] = &[
    ct_queue::command,
    crate::qos::command,
    crate::usage::command,
];

struct Row {
    name: String,
    text: String,
}

struct Banner {
    title: String,
    commands: Vec<Row>,
    links: Vec<Row>,
}

fn refused(why: String) -> Failure {
    Failure::CannotRun(why)
}

impl Row {
    fn of(entry: &Json, site: &Site) -> Result<Self, Failure> {
        if let Json::Map(_) = entry {
            return match (entry.get("name"), entry.get("text")) {
                (Json::Str(name), Json::Str(text)) => Ok(Row {
                    name: name.clone(),
                    text: text.clone(),
                }),
                _ => Err(refused(format!(
                    "banner row {}: it has a name and a text",
                    entry.repr()
                ))),
            };
        }
        let named = COMMANDS
            .iter()
            .map(|command| command())
            .find(|command| Some(command.name) == entry.as_str());
        let command =
            named.ok_or_else(|| refused(format!("banner: no command {}", entry.repr())))?;
        Ok(Row {
            name: command.name.to_owned(),
            text: command.summary.here(site),
        })
    }
}

/// Each text is one printed line. A newline would let a line read BANNER, which ends the
/// here-document, so that the rest ran as shell.
fn one_line(at: &str, text: &str) -> Result<(), Failure> {
    if text.chars().all(is_printable) {
        return Ok(());
    }
    Err(refused(format!(
        "banner {at}: {} holds a control character (a newline?); keep it to one line",
        repr(text)
    )))
}

impl Banner {
    fn of(settings: &Map, site: &Site) -> Result<Self, Failure> {
        let rows = |key: &str| -> Result<Vec<Row>, Failure> {
            let listed = settings.get(key).map(Json::items).unwrap_or_default();
            listed.iter().map(|entry| Row::of(entry, site)).collect()
        };
        Ok(Banner {
            title: settings.get("title").map_or("", Json::text).to_owned(),
            commands: rows("commands")?,
            links: rows("links")?,
        })
    }

    fn rows(&self) -> impl Iterator<Item = &Row> {
        self.commands.iter().chain(&self.links)
    }

    fn check(&self) -> Result<(), Failure> {
        one_line("title", &self.title)?;
        for row in self.rows() {
            one_line(&row.name, &row.name)?;
            one_line(&row.name, &row.text)?;
        }
        Ok(())
    }

    /// The banner as printed, a blank line above it and below: what the login prints next stands
    /// apart.
    fn draw(&self, theme: &Theme, columns: usize) -> String {
        let names = self.rows().map(|row| width(&row.name)).max().unwrap_or(0);
        // A row is three spaces, its name, two spaces and its text.
        let room = columns.saturating_sub(5 + names).max(ROOM);
        let widest = self
            .rows()
            .flat_map(|row| balanced(&row.text, room))
            .map(|line| width(&line))
            .max();
        // The rule spans the widest row, less its own indent of two, and no more than the width a
        // link may run past.
        let wide = (3 + names + widest.unwrap_or(0)).min(columns - 2);
        let rule = theme.glyphs.rule.repeat(wide);
        let rule = format!("  {}\n", theme.paint(Role::Rule, &rule));
        let under = " ".repeat(names);
        let drawn = |rows: &[Row], role: Role| -> String {
            let mut out = String::new();
            for row in rows {
                let gap = " ".repeat(names.saturating_sub(width(&row.name)));
                let name = theme.paint(role, &format!("{}{gap}", row.name));
                for (i, text) in balanced(&row.text, room).into_iter().enumerate() {
                    let text = theme.paint(Role::Sub, &text);
                    out.extend([
                        "   ",
                        if i == 0 { &name } else { &under },
                        "  ",
                        &text,
                        "\n",
                    ]);
                }
            }
            out
        };
        let title = format!("{}{}", theme.glyphs.section, self.title);
        let title = theme.paint(Style::Bold(Role::Acc), &title);
        let links = if self.links.is_empty() {
            String::new()
        } else {
            format!("{rule}{}", drawn(&self.links, Role::Info))
        };
        format!(
            "\n  {title}\n{rule}{}{links}\n",
            drawn(&self.commands, Role::Part)
        )
    }

    /// The banner at each width of `STEP` it differs in, from the one all its rows stand on one
    /// line at down to `NARROW`, the widest first.
    fn drawn(&self, theme: &Theme) -> Vec<(usize, String)> {
        let most = |of: fn(&Row) -> &str| self.rows().map(|row| width(of(row))).max().unwrap_or(0);
        let widest = (5 + most(|row| &row.name) + most(|row| &row.text)).max(NARROW);
        let mut found: Vec<(usize, String)> = Vec::new();
        for columns in (NARROW..widest).step_by(STEP).chain([widest]) {
            let banner = self.draw(theme, columns);
            if found.last().is_none_or(|(_, last)| *last != banner) {
                found.push((columns, banner));
            }
        }
        found.reverse();
        found
    }
}

/// The login shell's file that prints the banner of the terminal's width, once per login. Every
/// line of a banner is empty or indented and holds no newline, so none can read BANNER.
fn script(banners: &[(usize, String)]) -> String {
    let shown = |banner: &str| format!("cat <<'BANNER'\n{banner}BANNER\n");
    let (last, wider) = match banners.split_last() {
        Some(((_, last), wider)) => (last.as_str(), wider),
        None => ("", banners),
    };
    let branch = |(i, (columns, banner)): (usize, &(usize, String))| {
        let word = if i == 0 { "if" } else { "elif" };
        format!("{word} [ \"$1\" -ge {columns} ]; then\n{}", shown(banner))
    };
    let mut body: String = wider.iter().enumerate().map(branch).collect();
    body = if body.is_empty() {
        shown(last)
    } else {
        format!("{body}else\n{}fi\n", shown(last))
    };
    format!(
        "# The login banner, drawn at deploy time by roles/cluster_tools for each width of terminal.\n\
         _cluster_banner() {{\n{body}}}\n\
         if [ \"${{-#*i}}\" != \"$-\" ] && [ -z \"${{CLUSTER_BANNER_SHOWN-}}\" ] && [ -t 1 ] && [ -n \"${{SSH_TTY-}}\" ] \\\n    \
         && [ \"$(tty)\" = \"$SSH_TTY\" ] && [ ! -e \"$HOME/.hushlogin\" ]; then\n    \
         CLUSTER_BANNER_SHOWN=1\n    \
         export CLUSTER_BANNER_SHOWN\n    \
         _cluster_columns=$(stty size 2>/dev/null)\n    \
         _cluster_columns=${{_cluster_columns#* }}\n    \
         [ \"$_cluster_columns\" -gt 0 ] 2>/dev/null || _cluster_columns={COLUMNS}\n    \
         _cluster_banner \"$_cluster_columns\"\n    \
         unset _cluster_columns\n\
         fi\n\
         unset -f _cluster_banner\n"
    )
}

pub fn main(_: Vec<String>) -> ExitCode {
    run_main("banner", || {
        let settings = config::require("-", SETTINGS)?;
        let text = |key: &str| settings.get(key).and_then(Json::as_str);
        let banner = Banner::of(&settings, &Site::load())?;
        let flavour = match text("flavour") {
            None => Flavour::default(),
            Some(name) => Flavour::named(name).ok_or_else(|| {
                let known: Vec<&str> = Flavour::all().map(Flavour::name).collect();
                refused(format!(
                    "unknown flavour {}; choose one of {}",
                    repr(name),
                    known.join(", ")
                ))
            })?,
        };
        banner.check()?;
        let color = settings.get("color").is_none_or(Json::truthy);
        let theme = Theme::new(flavour, color.then_some(Depth::Direct), false, COLUMNS);
        let written = script(&banner.drawn(&theme));
        // As JSON: what runs this strips the newlines at the end of a command's output.
        output::write(&dumps(&Json::Str(written), Written::default()))?;
        Ok(OK)
    })
}
