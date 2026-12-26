//! What the shared data holds, whose it is and when it was last used.

use std::collections::BTreeMap;
use std::fs;
use std::ops::ControlFlow;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_prom::api::{At, Prometheus, value};
use ct_prom::textfile::{Series, render};
use ct_sys::at_once;
use ct_sys::exits::Failure;
use ct_sys::files::{write_atomic, write_textfile};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object, parse};
use ct_text::number::{float, truncate};
use ct_walk::{Clock, clock_known, last_use, table, walk};

use super::config::{Config, Watch};
use super::ledger::{Ledger, is, time_of, whole};
use crate::names;

/// How many entries are looked at together: enough that a slow disk answers many of them at once,
/// and few enough that people's own work on it goes on.
const WORKERS: usize = 8;
/// The files looked at per entry when reading its last use: an entry is a download kept as
/// published, so a few files; the bound keeps an odd one cheap.
const WALK_BUDGET: u64 = 100_000;
/// What `st_blocks` counts in, whatever the filesystem's own blocks are.
const BLOCK: u64 = 512;
/// How long a host's open watch may go unheard: ten of its saves, past a restart and a missed
/// scrape.
const WATCH_FRESH: f64 = 600.0;
const PROMETHEUS_TIMEOUT: Duration = Duration::from_secs(30);
/// The people who answer for the budget hold this part of what people hold, the largest first:
/// a level passed is theirs to bring down, not a small entry's requester's.
const ANSWERING: f64 = 0.5;
const DAY: f64 = 86400.0;

/// Each kind with the names directly under it ([`names::text`]) and their bytes on disk.
pub(super) type Sizes = Vec<(String, BTreeMap<String, i64>)>;

fn signed(bytes: u64) -> i64 {
    i64::try_from(bytes).unwrap_or(i64::MAX)
}

/// The sizes of everything there: nothing followed through a link, no other filesystem
/// entered. What goes while it is read is not counted.
pub(super) fn sizes(config: &Config) -> Sizes {
    let measured = |kind: &String| {
        let top = config.root.join(kind);
        let mut found = BTreeMap::new();
        if let Ok(own) = fs::symlink_metadata(&top) {
            let mut unbounded = u64::MAX;
            walk(&top, own.dev(), &[], &mut unbounded, |path, entry| {
                let below = path.strip_prefix(&top).unwrap_or(path);
                let name = below.iter().next().map(names::text).unwrap_or_default();
                *found.entry(name).or_insert(0) += signed(entry.blocks() * BLOCK);
                ControlFlow::Continue(())
            });
        }
        (kind.clone(), found)
    };
    at_once(&config.kinds, WORKERS, measured)
}

pub(super) fn by_kind(sizes: &Sizes) -> Vec<(String, i64)> {
    let summed =
        |(kind, names): &(String, BTreeMap<String, i64>)| (kind.clone(), names.values().sum());
    sizes.iter().map(summed).collect()
}

/// Who holds a part of the data, by the ledger.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Held {
    /// Its requester, who is active.
    Person,
    /// Its requester is no longer one of the people.
    Left,
    /// The config says another role of the site writes it.
    Site,
    /// No entry records it: nobody's.
    Nobody,
}

impl Held {
    fn word(self) -> &'static str {
        match self {
            Held::Person => "person",
            Held::Left => "left",
            Held::Site => "site",
            Held::Nobody => "none",
        }
    }
}

struct Part {
    /// "kind/name"
    name: String,
    bytes: i64,
    owner: String,
    held: Held,
}

fn parts(config: &Config, sizes: &Sizes, entries: &Map) -> Vec<Part> {
    let mut sizes: Vec<_> = sizes.iter().collect();
    sizes.sort();
    let mut out = Vec::new();
    for (kind, found) in sizes {
        for (name, &bytes) in found {
            let name = format!("{kind}/{name}");
            let owner = entries
                .get(&name)
                .map_or("", |entry| entry.get("requester").text());
            let listed = |names: &[String], one: &str| names.iter().any(|name| name == one);
            let held = match owner {
                "" if listed(&config.declared, &name) => Held::Site,
                "" => Held::Nobody,
                owner if config.people.is_empty() || listed(&config.people, owner) => Held::Person,
                _ => Held::Left,
            };
            let owner = owner.to_owned();
            out.push(Part {
                name,
                bytes,
                owner,
                held,
            });
        }
    }
    out
}

/// The people who answer for the budget: the active requesters, the largest holder first,
/// until their entries are [`ANSWERING`] of what people hold.
fn answering(parts: &[Part]) -> Vec<String> {
    let mut held: BTreeMap<&str, i64> = BTreeMap::new();
    for part in parts.iter().filter(|part| part.held == Held::Person) {
        *held.entry(&part.owner).or_default() += part.bytes;
    }
    let mut need = ANSWERING * float(held.values().sum());
    let mut largest: Vec<(&str, i64)> = held.into_iter().collect();
    largest.sort_by_key(|&(owner, bytes)| (std::cmp::Reverse(bytes), owner));
    let mut out = Vec::new();
    for (owner, bytes) in largest {
        if need <= 0.0 {
            break;
        }
        out.push(owner.to_owned());
        need -= float(bytes);
    }
    out.sort_unstable();
    out
}

/// When a finished entry was last used: the newest last use of its files, or its arrival when
/// none is later or its files are gone.
fn last_used(config: &Config, entry: &Json) -> Result<i64, Failure> {
    let mut newest = time_of(entry, &["ended", "asked"]);
    let place = config.place(entry.get("kind").text(), entry.get("name").text())?;
    if let Ok(own) = fs::symlink_metadata(&place) {
        let mut budget = WALK_BUDGET;
        walk(&place, own.dev(), &[], &mut budget, |_, file| {
            if !file.is_dir() {
                newest = newest.max(last_use(file, Clock::Access));
            }
            ControlFlow::Continue(())
        });
    }
    Ok(whole(newest))
}

/// By what the last use of the entries goes.
struct UseClock {
    /// When each entry was last opened, where the hosts' open watch says it.
    opens: BTreeMap<String, i64>,
    name: &'static str,
    known: bool,
    how: String,
}

/// The newest open of each entry over the hosts' open watches, as Prometheus has them. Known
/// only while every host reported lately: one not heard from may be opening anything.
fn watched(watch: &Watch, now: f64) -> UseClock {
    let clock = |opens, known, how| UseClock {
        opens,
        name: "watch",
        known,
        how,
    };
    let api = Prometheus::new(&watch.prometheus, PROMETHEUS_TIMEOUT, "");
    let asked = |query: &str| api.query(query, At::Now);
    let answers = asked("shared_data_watch_last_success_timestamp_seconds").and_then(|beats| {
        let opens = asked("max by (entry) (shared_data_watch_last_open_timestamp_seconds)")?;
        Ok((beats, opens))
    });
    let (beats, opens) = match answers {
        Ok(answers) => answers,
        Err(error) => return clock(BTreeMap::new(), false, format!("Prometheus: {error}")),
    };
    let mut heard: BTreeMap<&str, f64> = BTreeMap::new();
    for beat in &beats {
        let last = heard
            .entry(beat.dig(&["metric", "host"]).text())
            .or_default();
        *last = last.max(value(beat).unwrap_or(0.0));
    }
    let named = opens.iter().filter_map(|open| {
        let entry = open.dig(&["metric", "entry"]).text();
        (!entry.is_empty()).then(|| (entry.to_owned(), truncate(value(open).unwrap_or(0.0))))
    });
    let named = named.collect();
    let unheard = |host: &&String| now - heard.get(host.as_str()).unwrap_or(&0.0) > WATCH_FRESH;
    let late: Vec<&str> = watch
        .hosts
        .iter()
        .filter(unheard)
        .map(String::as_str)
        .collect();
    if late.is_empty() {
        let how = format!("the open watch on {} hosts", watch.hosts.len());
        return clock(named, true, how);
    }
    clock(
        named,
        false,
        format!("no open watch heard from {}", late.join(", ")),
    )
}

/// The hosts' open watch where it runs, else the access times where the filesystem records them.
fn use_clock(config: &Config, now: f64) -> UseClock {
    if let Some(watch) = &config.watch {
        return watched(watch, now);
    }
    let (known, how) = match table() {
        Ok(table) => {
            let clock = clock_known(&config.root, Clock::Access, &table);
            (clock.known, clock.why)
        }
        Err(error) => {
            let why = ct_sys::exits::numbered(&error);
            (false, format!("the mount table cannot be read: {why}"))
        }
    };
    UseClock {
        opens: BTreeMap::new(),
        name: "access",
        known,
        how,
    }
}

/// What the bot is told: the ledger, each finished entry with when it was last used, the usage
/// against the budget, the cleanup's mode and whether its clock is known.
pub(super) fn listing(config: &Config, now: f64) -> Result<Json, Failure> {
    let clock = use_clock(config, now);
    let mut ledger = Ledger::read(config)?;
    let mut used = Map::new();
    let names: Vec<String> = ledger.0.keys().map(str::to_owned).collect();
    // Each is a walk of its files, and whoever asked waits for all of them.
    let lasts = at_once(&names, WORKERS, |name| {
        let entry = ledger.0.get(name).filter(|entry| is(entry, "done"))?;
        let opened = clock.opens.get(name).copied().unwrap_or(0);
        Some(last_used(config, entry).map(|last| last.max(opened)))
    });
    for (name, last) in names.into_iter().zip(lasts) {
        let last = last.transpose()?;
        let Some(entry) = ledger.0.get_mut(&name) else {
            continue;
        };
        if let Json::Map(entry) = entry {
            // Recorded by a button before the access times counted.
            entry.remove("uses");
            if let Some(last) = last {
                entry.insert("used", last.into());
            }
            if let Some(last) = entry.get("used").filter(|_| clock.known) {
                used.insert(name.as_str(), last.clone());
            }
        }
    }
    let kept = object([("at", whole(now).into()), ("used", Json::Map(used))]);
    let style = Style {
        sort_keys: true,
        ..Style::default()
    };
    let text = names::to_json(&dumps(&kept, style)) + "\n";
    write_atomic(&config.beside_ledger(".used"), &text, 0o644)?;
    let kinds = ledger.measured(config, None)?;
    let total: i64 = kinds.iter().map(|(_, bytes)| bytes).sum();
    let kinds = kinds.into_iter().map(|(kind, bytes)| (kind, bytes.into()));
    Ok(object([
        ("entries", Json::Map(ledger.0)),
        ("kinds", Json::Map(kinds.collect())),
        ("used", total.into()),
        ("budget", config.budget.into()),
        ("cleanup", config.cleanup.to_string().into()),
        ("clock", clock.name.into()),
        ("clock_known", clock.known.into()),
        ("clock_how", clock.how.into()),
    ]))
}

/// The mount point a path is on.
fn mount_point(path: &Path) -> PathBuf {
    let mut path = fs::canonicalize(path).unwrap_or_else(|_| path.to_owned());
    let own = |path: &Path| {
        fs::symlink_metadata(path)
            .map(|entry| (entry.dev(), entry.ino()))
            .ok()
    };
    while let Some(above) = path.parent().map(Path::to_owned) {
        if let (Some((device, _)), Some((up, _))) = (own(&path), own(&above))
            && device != up
        {
            break;
        }
        path = above;
    }
    path
}

/// The series of a run.
#[derive(Default)]
struct Values(BTreeMap<Series, String>);

impl Values {
    fn set(&mut self, name: &str, labels: &[(&str, &str)], value: i64) {
        self.0.insert(Series::new(name, labels), value.to_string());
    }
}

/// What the check found of each adopted entry: the files that differ, and when one that no
/// check finished came.
fn verification(config: &Config, entries: &Map, values: &mut Values) {
    for (part, entry) in entries {
        let labels = [("part", part), ("user", entry.get("requester").text())];
        let manifest = config.manifest(entry.get("kind").text(), entry.get("name").text());
        if let Some(verified) = entry.find("verified") {
            let bad = i64::try_from(verified.get("bad").items().len()).unwrap_or(i64::MAX);
            values.set("shared_data_verified_bad_files", &labels, bad);
        } else if is(entry, "done") && manifest.exists() {
            let came = whole(time_of(entry, &["ended", "asked"]));
            values.set("shared_data_unverified_since_seconds", &labels, came);
        }
    }
}

/// Each finished entry's last use the last listing judged (none while its clock was unknown),
/// and the time after which one counts as unused.
fn unused(config: &Config, entries: &Map, values: &mut Values) {
    if let Some(days) = config.stale_days {
        values.set("shared_data_stale_seconds", &[], truncate(days * DAY));
    }
    // Until a listing wrote it, there is none.
    let text = fs::read_to_string(config.beside_ledger(".used")).unwrap_or_default();
    let kept = parse(&names::from_json(&text)).unwrap_or_default();
    for (part, entry) in entries {
        if let Some(last) = kept
            .get("used")
            .get(part)
            .as_float()
            .filter(|_| is(entry, "done"))
        {
            let labels = [("part", part), ("user", entry.get("requester").text())];
            values.set(
                "shared_data_last_used_timestamp_seconds",
                &labels,
                truncate(last),
            );
        }
    }
}

/// Measures everything and writes the metrics: a daily run's, or an hourly one's.
pub(super) fn metrics(config: &Config, now: f64) -> Result<(), Failure> {
    let entries = Ledger::read(config)?.0;
    let mut values = Values::default();
    let count = i64::try_from(entries.len()).unwrap_or(i64::MAX);
    values.set("shared_data_entries", &[], count);
    let known = use_clock(config, now).known;
    values.set("shared_data_clock_known", &[], known.into());
    values.set(
        "shared_data_last_success_timestamp_seconds",
        &[],
        whole(now),
    );
    let filesystem = names::text(mount_point(&config.root).as_os_str());
    let own = [
        ("filesystem", filesystem.as_str()),
        ("project", &config.project),
    ];
    let sizes = sizes(config);
    let kinds = by_kind(&sizes);
    let measured: Map = kinds
        .iter()
        .map(|(kind, bytes)| (kind.as_str(), Json::from(*bytes)))
        .collect();
    let measured = object([("at", whole(now).into()), ("kinds", Json::Map(measured))]);
    let text = dumps(&measured, Style::default()) + "\n";
    write_atomic(&config.beside_ledger(".measured"), &text, 0o644)?;
    verification(config, &entries, &mut values);
    unused(config, &entries, &mut values);
    let parts = parts(config, &sizes, &entries);
    for part in &parts {
        let [filesystem, project] = own;
        let labels = [
            ("part", part.name.as_str()),
            ("user", &part.owner),
            ("held", part.held.word()),
            filesystem,
            project,
        ];
        values.set("disk_quota_project_part_bytes", &labels, part.bytes);
    }
    let [filesystem, project] = own;
    for owner in answering(&parts) {
        let labels = [("owner", owner.as_str()), filesystem, project];
        values.set("disk_quota_project_owner", &labels, 1);
    }
    if config.usage_metrics {
        let total = kinds.iter().map(|(_, bytes)| bytes).sum();
        values.set("disk_quota_project_used_bytes", &own, total);
        let warn = truncate(float(config.budget) * config.warn_fraction);
        for (kind, limit) in [("hard", config.budget), ("warn", warn)] {
            let labels = [("kind", kind), filesystem, project];
            values.set("disk_quota_project_limit_bytes", &labels, limit);
        }
    }
    let text = names::metrics(&render(&values.0));
    write_textfile(&config.textfile, &text, config.textfile_kept.as_deref())
}
