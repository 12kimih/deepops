//! The text a login prints: a title, the commands people should know, and where to find things,
//! in the one palette of every command.
//!
//! It is drawn once, as a host is configured, so a login only prints it: as the text itself,
//! which `pam_motd` prints, or as a script for `update-motd.d`. There the text stands in a quoted
//! here-document, so a title that holds $ or a backquote is printed as written and never run.
//! Every line fits a terminal of 80 columns: a longer text goes on under its own column. A link
//! is never broken: one longer than the room runs past.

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

/// The width a terminal opens at: no login may take more for granted.
const COLUMNS: usize = 80;
/// The least a row's text gets beside a long name.
const ROOM: usize = 20;
const SETTINGS: Keys<'static> = Keys {
    needed: &[("title", Kind::Text)],
    optional: &[
        ("commands", Kind::List),
        ("links", Kind::List),
        ("flavour", Kind::Text),
        ("color", Kind::Flag),
        ("form", Kind::Text),
    ],
    retired: &[],
};
/// The commands a row may name by their name alone: each says what its own definition says.
const COMMANDS: &[fn() -> Command] = &[
    ct_queue::command,
    crate::qos::command,
    crate::usage::command,
];

/// What a banner is written as.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Form {
    Script,
    Text,
}

impl Form {
    fn named(name: &str) -> Result<Self, Failure> {
        match name {
            "script" => Ok(Form::Script),
            "text" => Ok(Form::Text),
            _ => Err(refused(format!(
                "form is one of script, text, not {}",
                repr(name)
            ))),
        }
    }
}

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
    fn draw(&self, theme: &Theme) -> String {
        let names = self.rows().map(|row| width(&row.name)).max().unwrap_or(0);
        // A row is three spaces, its name, two spaces and its text.
        let room = COLUMNS.saturating_sub(5 + names).max(ROOM);
        let widest = self
            .rows()
            .flat_map(|row| balanced(&row.text, room))
            .map(|line| width(&line))
            .max();
        // The rule spans the widest row, less its own indent of two.
        let rule = theme.glyphs.rule.repeat(3 + names + widest.unwrap_or(0));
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
}

/// The script that prints the banner. Its every line is empty or indented and holds no newline,
/// so none can read BANNER.
fn script(banner: &str) -> String {
    format!(
        "#!/bin/sh\n\
         # Printed once per login by update-motd; drawn at deploy time by roles/cluster_tools.\n\
         cat <<'BANNER'\n{banner}BANNER\n"
    )
}

pub fn main(_: Vec<String>) -> ExitCode {
    run_main("banner", || {
        let settings = config::require("-", SETTINGS)?;
        let text = |key: &str| settings.get(key).and_then(Json::as_str);
        let form = Form::named(text("form").unwrap_or("script"))?;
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
        let drawn = banner.draw(&theme);
        let written = match form {
            Form::Script => script(&drawn),
            Form::Text => drawn,
        };
        // As JSON: what runs this strips the newlines at the end of a command's output, and the
        // banner's last line is the blank one.
        output::write(&dumps(&Json::Str(written), Written::default()))?;
        Ok(OK)
    })
}
