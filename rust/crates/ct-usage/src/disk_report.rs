//! What every counted filesystem holds and whose it is, from the disk quota metrics: the day's
//! report, the notices at a limit and `usage storage` are all made of it.

mod card;
mod levels;
mod purge;
mod rule;

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use ct_prom::api::{At, Error, Prometheus, host_of, value};
use ct_site::facts::Site;
use ct_site::rules;
use ct_text::Json;
use indexmap::IndexMap;

pub use self::card::Card;
pub use self::levels::{
    Amounts, Described, HELD, Kind, Past, REFUSED, RELEASED, Row, What, change, consequences,
    level_text, over_warn, part_lines, parts_of, projects_owned, starts_at, starts_text,
};
pub use self::purge::{
    PURGE_AGAIN, PURGE_FORGET, PURGE_MISSED, PURGE_TOLD, Person, Purge, Removed, purge_told_at,
    purge_told_metrics,
};
pub use self::rule::{amounts_text, measure};

const DAY: f64 = 86_400.0;

/// The command that shows a person their own use, on any host.
pub fn usage_command() -> &'static str {
    rules::by_id("disk").map_or("", |rule| rule.check)
}

/// A counted filesystem.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Place {
    pub host: String,
    pub filesystem: String,
}

impl Place {
    fn new(host: &str, filesystem: &str) -> Self {
        Place {
            host: host.to_owned(),
            filesystem: filesystem.to_owned(),
        }
    }

    /// As every message names it: a shared one by its path alone, the same on every node; a
    /// node's own disk with its host.
    pub fn name(&self, shared: bool) -> String {
        if shared {
            self.filesystem.clone()
        } else {
            format!("{}:{}", self.host, self.filesystem)
        }
    }

    /// Its place among others: by the hosts' order, then by its path.
    pub fn order(&self, site: &Site) -> impl Ord + use<> {
        (site.host_key(&self.host), self.filesystem.clone())
    }
}

/// What a person, or a project, is counted by: the place and their name there.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Holder {
    pub place: Place,
    pub name: String,
}

impl Holder {
    /// Its place among others: by the place's, then by its name.
    pub fn order(&self, site: &Site) -> impl Ord + use<> {
        (self.place.order(site), self.name.clone())
    }
}

/// What someone holds on a filesystem and their levels there, 0 for none.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Entry {
    pub used: f64,
    /// A day ago; None when it was not counted then.
    pub before: Option<f64>,
    pub warn: f64,
    pub hard: f64,
    pub inodes: f64,
    pub inode_warn: f64,
    pub inode_hard: f64,
    /// When an announced limit starts; 0 for one enforced.
    pub from: f64,
    pub shared: bool,
}

impl Entry {
    /// Whether it has any level: a filesystem only counted has none.
    pub fn is_limited(&self) -> bool {
        [self.warn, self.hard, self.inode_warn, self.inode_hard]
            .iter()
            .any(|level| *level != 0.0)
    }

    /// Whether its hard limit is the kernel's now; an announced one refuses nothing yet.
    pub fn is_enforced(&self) -> bool {
        self.from == 0.0
    }
}

/// A disk's figures, where `node_exporter` gives them.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Disk {
    pub size: Option<f64>,
    pub free: Option<f64>,
    pub free_before: Option<f64>,
}

/// A folder worth cleaning.
#[derive(Debug, Clone, PartialEq)]
pub struct Folder {
    pub path: String,
    pub user: String,
    pub bytes: f64,
    pub unused_days: i64,
}

/// A part of a project's tree, and whose it is.
#[derive(Debug, Clone, PartialEq)]
pub struct Part {
    pub part: String,
    pub owner: String,
    /// How the owner holds it: "person" for one they hold themselves.
    pub held: String,
    pub bytes: f64,
}

/// Everything the report shows as of a time.
#[derive(Debug, Clone, Default)]
pub struct Report {
    pub now: f64,
    /// The places shown, in the site's order.
    pub disks: IndexMap<Place, Disk>,
    /// Those only counted, left out.
    pub hidden: Vec<Place>,
    pub users: IndexMap<Holder, Entry>,
    pub projects: IndexMap<Holder, Entry>,
    /// Who answers for a project.
    pub owners: HashMap<Holder, Vec<String>>,
    /// The parts of a project, the largest first.
    pub parts: IndexMap<Holder, Vec<Part>>,
    /// When each host last reported.
    pub reported: IndexMap<String, f64>,
    pub cleanup: IndexMap<Place, Vec<Folder>>,
    pub shared: Vec<Place>,
    /// Whose order of hosts lists go by.
    pub site: Site,
}

/// The value of each series of an instant query, by its host and so many of its labels.
pub type Series<const N: usize> = IndexMap<(String, [String; N]), f64>;

/// The series of an instant query, by their hosts and these labels.
pub fn series<const N: usize>(
    prometheus: &Prometheus,
    expression: &str,
    labels: [&str; N],
    at: At,
) -> Result<Series<N>, Error> {
    let samples = prometheus.query(expression, at)?;
    let each = samples.iter().filter_map(|sample| {
        let metric = sample.get("metric");
        let named = labels.map(|label| metric.get(label).text().to_owned());
        Some(((host_of(metric).to_owned(), named), value(sample)?))
    });
    Ok(each.collect())
}

/// Whether an expression is a metric's name, with its labels or without.
fn is_metric(expression: &str) -> bool {
    let (name, labels) = match expression.split_once('{') {
        Some((name, rest)) => (name, rest.strip_suffix('}')),
        None => (expression, Some("")),
    };
    let letter = |c: char| c.is_ascii_alphanumeric() || c == '_' || c == ':';
    !name.is_empty()
        && name.chars().all(letter)
        && !name.starts_with(|c: char| c.is_ascii_digit())
        && labels.is_some_and(|labels| !labels.contains(['{', '}']))
}

/// A figure of an entry, to be filled.
type Field = fn(&mut Entry) -> &mut f64;

/// The questions of one report.
struct Asked<'p> {
    prometheus: &'p Prometheus,
    now: f64,
    /// The time growth is counted from, for the report people read; a host silent for less than a
    /// day keeps what it last said there.
    since: Option<f64>,
}

impl Asked<'_> {
    fn get<const N: usize>(
        &self,
        expression: &str,
        labels: [&str; N],
        at: f64,
    ) -> Result<Series<N>, Error> {
        let at = At::Time(at);
        if self.since.is_some() && is_metric(expression) {
            // A host that reports now has its own series alone.
            let either = format!(
                "({expression} or (last_over_time({expression}[1d]) unless on (instance) {expression}))"
            );
            return series(self.prometheus, &either, labels, at);
        }
        series(self.prometheus, expression, labels, at)
    }

    fn places(&self, expression: &str, label: &str, at: f64) -> Result<HashMap<Place, f64>, Error> {
        let found = self.get(expression, [label], at)?;
        let each = found.into_iter();
        Ok(each
            .map(|((host, [filesystem]), value)| (Place { host, filesystem }, value))
            .collect())
    }

    fn hosts(&self, expression: &str) -> Result<IndexMap<String, f64>, Error> {
        let found = self.get(expression, [], self.now)?;
        Ok(found
            .into_iter()
            .map(|((host, []), value)| (host, value))
            .collect())
    }

    fn held(&self, metrics: &Metrics) -> Result<IndexMap<Holder, Entry>, Error> {
        let get = |expression: &str, at| {
            let found = self.get(expression, ["filesystem", metrics.label], at)?;
            let each = found
                .into_iter()
                .map(|((host, [filesystem, name]), value)| {
                    let place = Place { host, filesystem };
                    (Holder { place, name }, value)
                });
            Ok::<IndexMap<Holder, f64>, Error>(each.collect())
        };
        let before = match self.since {
            Some(since) => get(metrics.used, since)?,
            None => IndexMap::new(),
        };
        let mut found: IndexMap<Holder, Entry> = IndexMap::new();
        for (holder, used) in get(metrics.used, self.now)? {
            let before = before.get(&holder).copied();
            let entry = Entry {
                used,
                before,
                ..Entry::default()
            };
            found.insert(holder, entry);
        }
        let level = |limits: &str, kind| format!("{limits}{{kind=\"{kind}\"}}");
        let mut fields: Vec<(String, Field)> = vec![
            (level(metrics.limits, "warn"), |entry| &mut entry.warn),
            (level(metrics.limits, "hard"), |entry| &mut entry.hard),
        ];
        if let Some(inodes) = &metrics.inodes {
            fields.extend::<[(String, Field); 4]>([
                (inodes.starts.to_owned(), |entry| &mut entry.from),
                (inodes.used.to_owned(), |entry| &mut entry.inodes),
                (level(inodes.limits, "warn"), |entry| &mut entry.inode_warn),
                (level(inodes.limits, "hard"), |entry| &mut entry.inode_hard),
            ]);
        }
        for (expression, field) in fields {
            for (holder, value) in get(&expression, self.now)? {
                if let Some(entry) = found.get_mut(&holder) {
                    *field(entry) = value;
                }
            }
        }
        Ok(found)
    }
}

/// The metrics of a kind of holder.
struct Metrics {
    label: &'static str,
    used: &'static str,
    limits: &'static str,
    inodes: Option<Inodes>,
}

/// What people alone have: their files counted, and limits announced before they start.
struct Inodes {
    used: &'static str,
    limits: &'static str,
    starts: &'static str,
}

const USERS: Metrics = Metrics {
    label: "user",
    used: "disk_quota_used_bytes",
    limits: "disk_quota_limit_bytes",
    inodes: Some(Inodes {
        used: "disk_quota_used_inodes",
        limits: "disk_quota_limit_inodes",
        starts: "disk_quota_limit_from_timestamp_seconds",
    }),
};
const PROJECTS: Metrics = Metrics {
    label: "project",
    used: "disk_quota_project_used_bytes",
    limits: "disk_quota_project_limit_bytes",
    inodes: None,
};

/// A figure of the disks behind the counted filesystems: `node_exporter`'s mount point is the
/// quota metrics' filesystem.
fn of_disks(metric: &str) -> String {
    format!(
        "max by (instance, host, mountpoint) ({metric}) and on (instance, mountpoint) \
         label_replace(count by (instance, filesystem) (disk_quota_used_bytes or disk_quota_project_used_bytes), \
         \"mountpoint\", \"$1\", \"filesystem\", \"(.*)\")"
    )
}

/// The places the nodes mount over NFS, as their mounts name them (`server:/path`).
pub fn exports(prometheus: &Prometheus, at: At) -> Result<HashSet<Place>, Error> {
    let found = prometheus.query(
        "count by (export) (node_mountstats_nfs_age_seconds_total)",
        at,
    )?;
    let each = found.iter().filter_map(|sample| {
        let export = sample.dig(&["metric", "export"]).text();
        let (host, path) = export.split_once(':')?;
        (!host.is_empty() && !path.is_empty()).then(|| Place::new(host, path))
    });
    Ok(each.collect())
}

/// The places the report shows: the people's, where anyone's space has a level; while none has
/// one, every counted place. One reported as 0 is a guard on a host's own disk, left out.
fn shown(
    holders: &[&IndexMap<Holder, Entry>],
    reported: &HashMap<Place, f64>,
) -> (HashSet<Place>, HashSet<Place>) {
    let guard = |place: &Place| reported.get(place).is_some_and(|value| *value == 0.0);
    let all = || holders.iter().flat_map(|holders| holders.iter());
    let counted: HashSet<Place> = all().map(|(holder, _)| holder.place.clone()).collect();
    let limited: HashSet<Place> = all()
        .filter(|(holder, entry)| entry.is_limited() && !guard(&holder.place))
        .map(|(holder, _)| holder.place.clone())
        .collect();
    let places = if limited.is_empty() {
        counted
            .iter()
            .filter(|place| !guard(place))
            .cloned()
            .collect()
    } else {
        limited
    };
    let hidden = counted.difference(&places).cloned().collect();
    (places, hidden)
}

fn in_order(places: impl IntoIterator<Item = Place>, site: &Site) -> Vec<Place> {
    let mut places: Vec<Place> = places.into_iter().collect();
    places.sort_by_cached_key(|place| place.order(site));
    places
}

impl Report {
    /// Everything as of a time: each query is asked at it, so an earlier day's report is drawn
    /// from what Prometheus held then. None when no disk usage is counted anywhere. `since` is for
    /// the report people read: with what was held then, a day's first midnight, and with the hosts
    /// silent for less than a day, as they last reported; without it, what a notice or a hold goes
    /// by.
    pub fn collect(
        prometheus: &Prometheus,
        now: f64,
        since: Option<f64>,
        site: &Site,
    ) -> Result<Option<Self>, Error> {
        let asked = Asked {
            prometheus,
            now,
            since,
        };
        let mut users = asked.held(&USERS)?;
        let mut projects = asked.held(&PROJECTS)?;
        if users.is_empty() && projects.is_empty() {
            return Ok(None);
        }
        let shared = exports(prometheus, At::Time(now))?;
        for (holder, entry) in users.iter_mut().chain(projects.iter_mut()) {
            entry.shared = shared.contains(&holder.place);
        }
        let size = of_disks("node_filesystem_size_bytes");
        let free = of_disks("node_filesystem_avail_bytes");
        let sizes = asked.places(&size, "mountpoint", now)?;
        let frees = asked.places(&free, "mountpoint", now)?;
        let before = match since {
            Some(since) => asked.places(&free, "mountpoint", since)?,
            None => HashMap::new(),
        };
        let reported = asked.places("disk_quota_filesystem_reported", "filesystem", now)?;
        let (places, hidden) = shown(&[&users, &projects], &reported);
        let shared: Vec<Place> = shared
            .into_iter()
            .filter(|place| places.contains(place) || hidden.contains(place))
            .collect();
        let mut cleanup = asked.cleanup()?;
        cleanup.retain(|place, _| places.contains(place));
        let disk = |place: &Place| Disk {
            size: sizes.get(place).copied(),
            free: frees.get(place).copied(),
            free_before: before.get(place).copied(),
        };
        Ok(Some(Report {
            now,
            disks: in_order(places, site)
                .into_iter()
                .map(|place| {
                    let disk = disk(&place);
                    (place, disk)
                })
                .collect(),
            hidden: in_order(hidden, site),
            owners: asked.owners()?,
            parts: asked.parts()?,
            reported: asked.hosts("disk_quota_last_success_timestamp_seconds")?,
            cleanup,
            shared: in_order(shared, site),
            users,
            projects,
            site: site.clone(),
        }))
    }

    /// A place as every message names it.
    pub fn name(&self, place: &Place) -> String {
        place.name(self.shared.contains(place))
    }
}

impl Asked<'_> {
    /// The folders worth cleaning, the most worth it first.
    fn cleanup(&self) -> Result<IndexMap<Place, Vec<Folder>>, Error> {
        let labels = ["filesystem", "path", "user"];
        let bytes = self.get("disk_cleanup_candidate_bytes", labels, self.now)?;
        let unused = self.get("disk_cleanup_candidate_unused_days", labels, self.now)?;
        let mut found: IndexMap<Place, Vec<Folder>> = IndexMap::new();
        for (key, bytes) in bytes {
            let days = unused.get(&key).copied().unwrap_or(0.0);
            let (host, [filesystem, path, user]) = key;
            found
                .entry(Place { host, filesystem })
                .or_default()
                .push(Folder {
                    path,
                    user,
                    bytes,
                    unused_days: ct_text::number::truncate(days),
                });
        }
        let worth = |folder: &Folder| folder.bytes * ct_text::number::float(folder.unused_days);
        for folders in found.values_mut() {
            folders.sort_by(|one, other| {
                let by_worth = worth(other).total_cmp(&worth(one));
                by_worth.then_with(|| one.path.cmp(&other.path))
            });
        }
        Ok(found)
    }

    fn owners(&self) -> Result<HashMap<Holder, Vec<String>>, Error> {
        let labels = ["filesystem", "project", "owner"];
        let found = self.get("disk_quota_project_owner", labels, self.now)?;
        let mut owners: HashMap<Holder, Vec<String>> = HashMap::new();
        for (host, [filesystem, name, owner]) in found.into_keys().collect::<BTreeSet<_>>() {
            let place = Place { host, filesystem };
            owners
                .entry(Holder { place, name })
                .or_default()
                .push(owner);
        }
        Ok(owners)
    }

    fn parts(&self) -> Result<IndexMap<Holder, Vec<Part>>, Error> {
        let labels = ["filesystem", "project", "part", "user", "held"];
        let found = self.get("disk_quota_project_part_bytes", labels, self.now)?;
        let mut parts: IndexMap<Holder, Vec<Part>> = IndexMap::new();
        for ((host, [filesystem, name, part, owner, held]), bytes) in found {
            let place = Place { host, filesystem };
            parts.entry(Holder { place, name }).or_default().push(Part {
                part,
                owner,
                held,
                bytes,
            });
        }
        for found in parts.values_mut() {
            found.sort_by(|one, other| {
                let by_size = other.bytes.total_cmp(&one.bytes);
                by_size.then_with(|| one.part.cmp(&other.part))
            });
        }
        Ok(parts)
    }
}

/// Everything told, by key: when.
pub type Told = BTreeMap<String, Json>;
