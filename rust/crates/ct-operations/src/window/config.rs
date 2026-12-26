//! The settings of a window, as `roles/maintenance_window` writes them, and what makes a config a
//! rehearsal's.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use ct_notify::notices::Medium;
use ct_site::config::{Error, Keys, Kind, require};
use ct_site::enforcement::{Allowed, Mode};
use ct_sys::exits::Failure;
use ct_text::json::{self, Map};
use ct_text::text::{of_file, repr, words};
use ct_text::{Json, number};

use super::moment::{Moment, is_minute};
use super::works::{KINDS, Work, private};
use crate::ended;

const KEYS: [(&str, Kind); 7] = [
    ("name", Kind::Text),
    ("start", Kind::Text),
    ("end", Kind::Text),
    ("works", Kind::List),
    ("armed", Kind::Flag),
    ("state_file", Kind::Text),
    ("textfile", Kind::Text),
];
const OPTIONAL: [(&str, Kind); 18] = [
    ("title", Kind::Text),
    ("token_file", Kind::Text),
    ("channel", Kind::Text),
    ("admin_channel", Kind::Text),
    ("dm_log_channel", Kind::Text),
    ("admin_group_id", Kind::Text),
    ("members", Kind::Map),
    ("notify_medium", Kind::Text),
    ("email_domain", Kind::Text),
    ("command", Kind::List),
    ("sshd_ports", Kind::List),
    ("login_users", Kind::List),
    ("job_wait_seconds", Kind::Whole),
    ("extend_minutes", Kind::Whole),
    ("hold_hours", Kind::Whole),
    ("notify_day_hours", Kind::Whole),
    ("mode", Kind::Text),
    ("rehearsal", Kind::Flag),
];
/// The window the host really has: a rehearsal shares nothing with it.
const LIVE: &str = "/etc/cluster-tools/maintenance-window.json";

pub(super) struct Config {
    /// The reservation's.
    pub(super) name: String,
    /// As it is written, in this host's local time; "" for no window.
    pub(super) start: String,
    pub(super) end: String,
    pub(super) works: Vec<Work>,
    /// Whether the run carries the works itself; else an administrator runs `works`.
    pub(super) armed: bool,
    pub(super) state_file: PathBuf,
    pub(super) textfile: PathBuf,
    /// What the Slack lines call the window.
    pub(super) title: String,
    pub(super) token_file: String,
    /// Where the start, an extension and the end are said.
    pub(super) channel: String,
    pub(super) admin_channel: String,
    pub(super) dm_log_channel: String,
    pub(super) admin_group: String,
    /// The Slack member of each login, by an ID or an address.
    pub(super) members: Map,
    pub(super) medium: Medium,
    pub(super) email_domain: String,
    /// This program with its config, as an administrator runs it.
    pub(super) command: String,
    pub(super) sshd_ports: Vec<i64>,
    /// Logins whose key file must be readable at the end, and that prove the private directories.
    pub(super) login_users: Vec<String>,
    /// Seconds the cancelled jobs are waited for.
    pub(super) job_wait: f64,
    /// Seconds a work begun near the end extends it by.
    pub(super) extension: f64,
    /// Seconds a window that cannot end well stays closed, each time.
    pub(super) hold: f64,
    /// Seconds before the start at which people are told again.
    pub(super) told_again: f64,
    pub(super) mode: Mode,
    /// The works on directories made for it: Slurm, Slack, people's sessions and the start of a
    /// window are never touched.
    pub(super) rehearsal: bool,
}

fn wrong(path: &str, what: String) -> Failure {
    Failure::from(Error::Wrong {
        path: path.to_owned(),
        what,
    })
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &KEYS,
                optional: &OPTIONAL,
                retired: &["dry_run"],
            },
        )?;
        let config = Json::Map(config);
        let text = |key: &str| config.get(key).text().to_owned();
        let or = |key: &str, else_: &str| {
            let given = config.find(key);
            given.map_or(Json::Str(else_.to_owned()), Clone::clone)
        };
        let mode = Mode::read(&or("mode", "enforce"), "mode", path, Allowed::On)?;
        for key in ["start", "end"] {
            let minute = config.get(key).text();
            if !minute.is_empty() && !is_minute(minute) {
                let minute = repr(minute);
                let what = format!("{key} is YYYY-MM-DDTHH:MM or empty, not {minute}");
                return Err(wrong(path, what));
            }
        }
        let (start, end) = (text("start"), text("end"));
        if start.is_empty() != end.is_empty() {
            let what = "a window has a start and an end, or neither".to_owned();
            return Err(wrong(path, what));
        }
        if !start.is_empty() && Moment::of(&end) <= Moment::of(&start) {
            let what = format!("the window ends ({end}) after it starts ({start})");
            return Err(wrong(path, what));
        }
        let medium = Medium::read(&or("notify_medium", "slack"), path)?;
        let works = config.get("works").items();
        let works: Result<Vec<Work>, Failure> = works
            .iter()
            .map(|work| Work::read(work).map_err(|what| wrong(path, what)))
            .collect();
        let seconds = |key: &str, else_: i64, unit: i64| {
            let given = config
                .find(key)
                .map_or(else_, |n| n.as_int().unwrap_or(i64::MAX));
            number::float(given.saturating_mul(unit))
        };
        let words = |key: &str| {
            let items = config.get(key).items().iter();
            items.map(ended::shown).collect::<Vec<String>>()
        };
        let command = Some(words("command").join(" ")).filter(|command| !command.is_empty());
        let config = Config {
            name: text("name"),
            start,
            end,
            works: works?,
            armed: config.get("armed").truthy(),
            state_file: PathBuf::from(text("state_file")),
            textfile: PathBuf::from(text("textfile")),
            title: or("title", "Maintenance").text().to_owned(),
            token_file: text("token_file"),
            channel: text("channel"),
            admin_channel: text("admin_channel"),
            dm_log_channel: text("dm_log_channel"),
            admin_group: text("admin_group_id"),
            members: config.get("members").as_map().cloned().unwrap_or_default(),
            medium,
            email_domain: text("email_domain"),
            command: command.unwrap_or_else(|| "maintenance-window CONFIG".to_owned()),
            sshd_ports: words("sshd_ports")
                .iter()
                .filter_map(|port| number::parse_int(port))
                .collect(),
            login_users: words("login_users"),
            job_wait: seconds("job_wait_seconds", 300, 1),
            extension: seconds("extend_minutes", 60, 60),
            hold: seconds("hold_hours", 24, 3600),
            told_again: seconds("notify_day_hours", 24, 3600),
            mode,
            rehearsal: config.get("rehearsal").truthy(),
        };
        if config.rehearsal {
            config.check_rehearsal(path)?;
        }
        Ok(config)
    }

    /// Whether the window takes anything at all (`enforce`).
    pub(super) fn acts(&self) -> bool {
        self.mode == Mode::Enforce
    }

    /// Refuses a rehearsal that is not one. It asks for no go-ahead, so nothing of it may be the
    /// live window's, or outside the directory of its own state file.
    fn check_rehearsal(&self, path: &str) -> Result<(), Failure> {
        let refuse = |why: String| Err(wrong(path, format!("rehearsal: {why}")));
        let tree = resolved(self.state_file.parent().unwrap_or(Path::new("")));
        if tree == "/" {
            return refuse("its state file needs a directory made for it".to_owned());
        }
        let mut places = vec![resolved(&self.state_file), resolved(&self.textfile)];
        places.extend(self.works.iter().flat_map(Work::places).map(resolved));
        if let Some(place) = places.iter().find(|place| !is_under(place, &tree)) {
            return refuse(format!(
                "{place} is not in {tree}, the directory made for it"
            ));
        }
        let settings = || self.works.iter().filter_map(Work::settings);
        for own in settings() {
            let file = &own.file;
            let named = own.text.lines().flat_map(|line| {
                let line = line.split('#').next().unwrap_or_default();
                words(line).into_iter().take(2)
            });
            let mut named = named.filter(|named| !is_under(&resolved(named), &tree));
            if let Some(named) = named.next() {
                return refuse(format!("{file} would name {named}, which is not in {tree}"));
            }
            let there = match fs::read(file) {
                Ok(there) => of_file(there).ok(),
                Err(error) if error.kind() == io::ErrorKind::NotFound => continue,
                Err(error) => return Err(Failure::file(file, error)),
            };
            if there.as_ref() != Some(&own.text) {
                return refuse(format!(
                    "{file} holds other settings: it would take them away"
                ));
            }
        }
        let live = match Live::read() {
            Ok(None) => return Ok(()),
            Ok(Some(live)) => live,
            Err(why) => {
                return refuse(format!(
                    "{LIVE} cannot be read, so whether it is another window's is not known: {why}"
                ));
            }
        };
        if live.name == self.name {
            return refuse(format!("the name {} is the live window's", self.name));
        }
        let shares = |place: &&String| is_under(place, &tree) || is_under(&tree, place);
        if let Some(place) = live.places.iter().find(shares) {
            return refuse(format!("{tree} holds or is in {place}, the live window's"));
        }
        match settings().find(|own| live.settings.contains(&own.file)) {
            Some(own) => refuse(format!("{} is the live window's", own.file)),
            None => Ok(()),
        }
    }
}

/// What the host's own window has, read from its config without judging it.
struct Live {
    name: String,
    places: Vec<String>,
    settings: Vec<String>,
}

impl Live {
    /// None where the host has no window; why it cannot be told otherwise.
    fn read() -> Result<Option<Self>, String> {
        let bytes = match fs::read(LIVE) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(ended::words(&Failure::file(LIVE, error))),
        };
        let text = of_file(bytes).map_err(|error| error.to_string())?;
        let live = json::parse(&text).map_err(|error| error.to_string())?;
        if live.as_map().is_none() {
            return Err("not a JSON object".to_owned());
        }
        let works = match live.find("works") {
            None => &[][..],
            Some(Json::List(works)) if works.iter().all(|work| work.as_map().is_some()) => works,
            Some(_) => return Err("its works are no list of works".to_owned()),
        };
        let mut places = vec![live.get("state_file").text(), live.get("textfile").text()];
        for work in works {
            places.extend(["source", "home_root"].map(|key| work.get(key).text()));
            let lists = ["paths", "nested"].map(|key| work.get(key).items());
            places.extend(lists.into_iter().flatten().map(Json::text));
        }
        places.retain(|place| !place.is_empty());
        let files = works.iter().map(|work| work.get(private::FILE).text());
        Ok(Some(Live {
            name: live.get("name").text().to_owned(),
            places: places.into_iter().map(resolved).collect(),
            settings: files.map(str::to_owned).collect(),
        }))
    }
}

/// A path with every link in it followed, as far as it is there (`os.path.realpath`).
fn resolved(path: impl AsRef<Path>) -> String {
    let whole = std::path::absolute(path).unwrap_or_default();
    let mut below = Vec::new();
    let mut above = whole.as_path();
    let real = loop {
        if let Ok(real) = fs::canonicalize(above) {
            break real;
        }
        match (above.parent(), above.file_name()) {
            (Some(parent), Some(name)) => {
                below.push(name);
                above = parent;
            }
            _ => break above.to_owned(),
        }
    };
    let real = below
        .into_iter()
        .rev()
        .fold(real, |path, name| path.join(name));
    real.to_string_lossy().into_owned()
}

/// Whether a path is a directory or below it, by whole components.
pub(super) fn is_under(path: &str, root: &str) -> bool {
    path == root
        || path
            .strip_prefix(root.trim_end_matches('/'))
            .is_some_and(|rest| rest.starts_with('/'))
}

/// Refuses a work with a setting it does not know, or one of another kind than its own.
pub(super) fn check_settings(
    work: &Map,
    needed: &[(&str, Kind)],
    optional: &[(&str, Kind)],
) -> Result<(), String> {
    let known = || needed.iter().chain(optional);
    let mut extra: Vec<&str> = work
        .keys()
        .filter(|key| *key != "kind" && !known().any(|(own, _)| own == key))
        .collect();
    extra.sort_unstable();
    if !extra.is_empty() {
        return Err(format!("{}: not a setting of this work", extra.join(", ")));
    }
    for (key, kind) in known() {
        let given = work.get(key);
        let must = needed.iter().any(|(own, _)| own == key);
        if (must || given.is_some()) && !given.is_some_and(|given| kind.fits(given)) {
            return Err(format!("{key} is missing or not a {}", kind.name()));
        }
    }
    Ok(())
}

/// The kinds of work, as an error lists them.
pub(super) fn kinds() -> String {
    KINDS.join(", ")
}
