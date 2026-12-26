//! `boots`: whether the host shut down before each boot it came to, by its journal.
//!
//! One reading for what takes a node out of service that keeps going down and for what says that
//! a host came back so. A host that shuts down reaches systemd's shutdown.target, and the journal
//! of that boot has it; one that stopped where it stood does not.
//!
//! A crash can take the journal of its whole boot with it, as journald syncs every five minutes.
//! So each run of the command writes down the boot it runs in, and one written down that the
//! journal has no more, or without its shutdown, ended in a crash. A host whose journal is not
//! on disk forgets each boot with the next and cannot be judged, which is said.

use std::collections::HashSet;
use std::fs;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_sys::exits::{Failure, OK};
use ct_sys::kept::{self, Reader};
use ct_sys::{files, output, time};
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps};
use ct_text::number::{float, parse_float, round};
use ct_text::text::{lines, repr, strip, words};
use indexmap::IndexMap;

use crate::ask;

const NAME: &str = "boots";
pub(crate) const JOURNAL: &str = "/var/log/journal";
pub(crate) const MACHINE_ID: &str = "/etc/machine-id";
const BOOT_ID: &str = "/proc/sys/kernel/random/boot_id";
const UPTIME: &str = "/proc/uptime";
/// When each boot written down began (Unix time), by its number.
const RECORD: &str = "/var/lib/deepops/boots.json";
/// How many boots are written down.
const KEPT: usize = 200;
const TIMEOUT: Duration = Duration::from_secs(20);
/// systemd's "a unit started" (`SD_MESSAGE_UNIT_STARTED`, sd-messages(3)), of shutdown.target.
const SHUT_DOWN: [&str; 4] = [
    "--output-fields=_BOOT_ID",
    "_PID=1",
    "UNIT=shutdown.target",
    "MESSAGE_ID=39f53479d3a045ac8e11786248231fbf",
];

/// A boot: when it began, and whether the host shut down at its end; None for the one it is in.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Boot {
    pub(crate) began: f64,
    pub(crate) clean: Option<bool>,
}

/// What the journal told: the boots, oldest first, and what journalctl said of the files of it
/// that it left out. A boot of one counts as a crash where it was written down.
#[derive(Debug, Default)]
pub(crate) struct Told {
    pub(crate) boots: Vec<Boot>,
    pub(crate) left_out: Vec<String>,
}

/// What the journal is asked with, and where it is kept.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Journal<'a> {
    pub(crate) command: &'a str,
    pub(crate) kept: &'a str,
    pub(crate) machine: &'a str,
}

const OWN: Journal<'_> = Journal {
    command: "journalctl",
    kept: JOURNAL,
    machine: MACHINE_ID,
};

fn unread(why: impl std::fmt::Display) -> Failure {
    Failure::NoAnswer(format!("the journal's reply was not read: {why}"))
}

/// A field of an entry; one that is not there is named.
fn field<'j>(entry: &'j Json, name: &str) -> Result<&'j Json, Failure> {
    entry.find(name).ok_or_else(|| unread(repr(name)))
}

impl Journal<'_> {
    /// Whether this host's journal outlives a boot: journald writes it there.
    pub(crate) fn is_on_disk(self) -> bool {
        let machine = fs::read_to_string(self.machine);
        machine.is_ok_and(|id| Path::new(self.kept).join(strip(&id)).is_dir())
    }

    /// What journalctl prints; what it says beside it goes to `left_out`, once: it leaves out a
    /// file it cannot read, and succeeds.
    fn ask(self, arguments: &[&str], left_out: &mut Vec<String>) -> Result<String, Failure> {
        let mut argv = vec![self.command, "--quiet", "--no-pager", "--output=json"];
        argv.extend(arguments);
        let failed = |error| Failure::NoAnswer(format!("the journal was not read: {error}"));
        let (answer, errors) = ask::answer_and_errors(&argv, TIMEOUT).map_err(failed)?;
        for line in lines(&errors) {
            if !line.is_empty() && !left_out.iter().any(|known| known == line) {
                left_out.push(line.to_owned());
            }
        }
        Ok(answer)
    }

    /// When each boot the journal has began, by its number, in its order; and the boots that
    /// have their shutdown.
    fn boots(
        self,
        left_out: &mut Vec<String>,
    ) -> Result<(IndexMap<String, f64>, HashSet<String>), Failure> {
        let text = self.ask(&["--list-boots"], left_out)?;
        let text = if text.is_empty() { "[]" } else { &text };
        let listed = json::parse(text).map_err(unread)?;
        let mut ended = HashSet::new();
        for line in lines(&self.ask(&SHUT_DOWN, left_out)?) {
            let entry = json::parse(line).map_err(unread)?;
            ended.insert(field(&entry, "_BOOT_ID")?.text().to_owned());
        }
        let shape = || unread("it is no list of boots");
        let mut boots = Vec::new();
        for boot in listed.items() {
            boots.push((field(boot, "index")?.as_int().ok_or_else(shape)?, boot));
        }
        boots.sort_by_key(|(index, _)| *index);
        let mut began = IndexMap::new();
        for (_, boot) in boots {
            let id = field(boot, "boot_id")?.as_str().ok_or_else(shape)?;
            let first = field(boot, "first_entry")?.as_float().ok_or_else(shape)?;
            began.insert(id.to_owned(), first / 1e6);
        }
        Ok((began, ended))
    }

    /// The boots the journal has or this program wrote down, oldest first; the last is this one.
    /// One written down from before the journal's first is left out: the journal has let go of
    /// it. No answer where the journal is not kept, or does not answer.
    pub(crate) fn read(self) -> Result<Told, Failure> {
        if !self.is_on_disk() {
            let why = "no boot before this one can be judged: the journal is not kept on disk";
            return Err(Failure::NoAnswer(format!("{why} ({})", self.kept)));
        }
        let mut left_out = Vec::new();
        let (began, ended) = self.boots(&mut left_out)?;
        let Some((this, now)) = began.last().map(|(id, at)| (id.clone(), *at)) else {
            return Err(Failure::NoAnswer("the journal has no boot".to_owned()));
        };
        let first = began.values().copied().fold(f64::INFINITY, f64::min);
        let recorded = recorded(Reader::Passing)?;
        let lost = recorded
            .iter()
            .filter(|(id, at)| !began.contains_key(*id) && first < **at && **at < now);
        let mut before: Vec<(f64, bool)> = began
            .iter()
            .chain(lost)
            .filter(|(id, _)| **id != this)
            .map(|(id, at)| (*at, ended.contains(id)))
            .collect();
        before.sort_by(|(a, x), (b, y)| a.total_cmp(b).then(x.cmp(y)));
        let mut boots: Vec<Boot> = before
            .into_iter()
            .map(|(began, clean)| Boot {
                began,
                clean: Some(clean),
            })
            .collect();
        boots.push(Boot {
            began: now,
            clean: None,
        });
        Ok(Told { boots, left_out })
    }
}

/// When each boot written down began. What is no number is none.
fn recorded(reader: Reader) -> Result<IndexMap<String, f64>, Failure> {
    let then = "only the journal's boots are known";
    let found = kept::read(Path::new(RECORD), NAME, then, reader)?.unwrap_or_default();
    let number = |value: &Json| match value {
        Json::Bool(is) => Some(f64::from(u8::from(*is))),
        value => value.as_float(),
    };
    Ok(found
        .iter()
        .filter_map(|(id, at)| Some((id.to_owned(), number(at)?)))
        .collect())
}

fn text_of(path: &str) -> Result<String, Failure> {
    fs::read_to_string(path).map_err(|error| Failure::file(path, error))
}

/// Writes down the boot this is, once.
fn write_down() -> Result<(), Failure> {
    let this = strip(&text_of(BOOT_ID)?).replace('-', "");
    let known = recorded(Reader::Holding)?;
    if known.contains_key(&this) {
        return Ok(());
    }
    let uptime = text_of(UPTIME)?;
    let up = words(&uptime).first().and_then(|up| parse_float(up));
    let up = up.ok_or_else(|| Failure::NoAnswer(format!("{UPTIME} says no time")))?;
    let began = time::now() - up;
    let mut last: Vec<(String, f64)> = known.into_iter().collect();
    last.sort_by(|(_, a), (_, b)| a.total_cmp(b));
    let old = last.len().saturating_sub(KEPT - 1);
    let mut boots: Map = last
        .iter()
        .skip(old)
        .map(|(id, at)| (id.as_str(), Json::from(*at)))
        .collect();
    boots.insert(this, round(began).into());
    let path = Path::new(RECORD);
    if let Some(directory) = path.parent() {
        fs::create_dir_all(directory).map_err(|error| Failure::file(directory, error))?;
    }
    let style = Style {
        indent: Some(1),
        ..Style::default()
    };
    files::write_atomic(path, &(dumps(&Json::Map(boots), style) + "\n"), 0o644)
}

/// How many ends without a shutdown the host was back from since then.
fn unclean(boots: &[Boot], since: f64) -> usize {
    let is_crash = |pair: &&[Boot]| match pair {
        [ended, back] => ended.clean == Some(false) && back.began >= since,
        _ => false,
    };
    boots.windows(2).filter(is_crash).count()
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let number = |text: &str| parse_float(text).is_some();
    let parser = Parser::new(
        NAME,
        "Whether the host shut down before its boots.",
        vec![
            Arg::word("what")
                .choices(&["unclean"])
                .help("count the boots after no shutdown"),
            Arg::option(&["--hours"])
                .checked("float", number)
                .default("24")
                .help("how far back (default 24)"),
        ],
    );
    run_main(NAME, || {
        let given = parser.parse(arguments)?;
        let hours = given.text("hours").and_then(parse_float).unwrap_or(24.0);
        write_down()?;
        let told = OWN.read()?;
        for line in &told.left_out {
            output::say(&format!("{NAME}: {line}"));
        }
        let since = time::now() - hours * float(3600);
        output::write(&format!("{}\n", unclean(&told.boots, since)))?;
        Ok(OK)
    })
}
