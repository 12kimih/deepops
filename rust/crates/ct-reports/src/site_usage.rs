//! What the status messages of a site read whose clusters each keep their own Prometheus: the
//! GPUs, the disks and who holds them, each source in the order the config lists them.
//!
//! A source with a label match is a share of a cluster that is not this site's: its GPU-hours
//! count, its GPUs and disks do not. One that does not answer keeps its place, and the message
//! says so.

mod media;
mod message;
mod source;

use std::collections::BTreeSet;
use std::time::Duration;

use ct_prom::Prometheus;
use ct_prom::api::{At, Error, value};
use ct_site::Site;
use ct_text::Json;
use ct_text::number::truncate;
use indexmap::IndexMap;

pub use media::disk_of;
use media::{by_disk, raid_media};
pub use message::{Card, NO_ANSWER, NO_FIGURES, disk_message};
pub use source::{Source, load, own};

/// How long a source may take for an answer, and for a sign that it is back.
const ANSWER: Duration = Duration::from_secs(30);
const SIGN: Duration = Duration::from_secs(10);
/// Each GPU used outside Slurm now, once a card however many use it.
const OUTSIDE_GPUS: &str = "max by (host, device) (user_device:outside_gpu_util_ratio:max)";
/// The filesystems that hold nobody's data.
const PSEUDO: &str = "tmpfs|devtmpfs|overlay|squashfs|vfat|efivarfs|ramfs|nsfs|fuse.*";

impl Source {
    fn client(&self, timeout: Duration) -> Prometheus {
        Prometheus::new(&self.url, timeout, &self.token)
    }
}

/// Whether a source answers now.
pub fn answers(source: &Source) -> bool {
    source.client(SIGN).query("vector(1)", At::Now).is_ok()
}

/// The names of the sources that did not answer, by what is said of them ("name: why").
pub fn silent(failures: &[String]) -> Vec<&str> {
    let names = failures
        .iter()
        .map(|failure| failure.split(':').next().unwrap_or_default());
    let names: BTreeSet<&str> = names.collect();
    let (site, mut names) = (Site::load(), names.into_iter().collect::<Vec<_>>());
    names.sort_by_cached_key(|name| site.host_key(name));
    names
}

/// A source's GPUs now.
#[derive(Debug, Clone, Default)]
pub struct Gpus {
    /// Those its jobs hold.
    pub held: i64,
    /// All of them; None for a share of another cluster, and where nobody says.
    pub configured: Option<i64>,
    /// The mean use over ten minutes of those held, and of those used outside Slurm.
    pub used: Option<f64>,
    pub outside: i64,
    /// The jobs that wait, and the GPUs they wait for.
    pub waiting: (i64, i64),
    /// The nodes that are out; one where the source does not answer.
    pub down: i64,
    /// The jobs that leave their GPUs idle, by the caller's rule.
    pub idle: Vec<Json>,
}

/// The one figure a query gives, 0 for none.
fn figure(prometheus: &Prometheus, expression: &str) -> Result<i64, Error> {
    let samples = prometheus.query(expression, At::Now)?;
    Ok(samples.first().and_then(value).map_or(0, truncate))
}

fn gpus_of(
    source: &Source,
    idle: &dyn Fn(&Prometheus) -> Result<Vec<Json>, Error>,
) -> Result<Gpus, Error> {
    let prometheus = source.client(ANSWER);
    let share = !source.matching.is_empty();
    let select = if share {
        format!("{{{}}}", source.matching)
    } else {
        String::new()
    };
    let used = format!("max by (host, device) (job_device:dcgm_gpu_util_ratio:max{select})");
    let held = figure(
        &prometheus,
        &format!("count(max by (node, gpu) (slurm_gpu_allocated{select}))"),
    )?;
    let used = if share {
        used
    } else {
        format!("({used} or {OUTSIDE_GPUS})")
    };
    let expression = format!("avg(avg_over_time({used}[10m:1m]) and on (host, device) {used})");
    let samples = prometheus.query(&expression, At::Now)?;
    let mut gpus = Gpus {
        held,
        used: samples.first().and_then(value),
        ..Gpus::default()
    };
    if share {
        return Ok(gpus);
    }
    let own = |expression: &str| figure(&prometheus, expression);
    gpus.configured = Some(own("sum(slurm_gpu_configured)")?).filter(|gpus| *gpus != 0);
    gpus.outside = own(&format!("count({OUTSIDE_GPUS})"))?;
    gpus.waiting = (
        own("max(slurm_waiting_jobs)")?,
        own("max(slurm_waiting_gpus)")?,
    );
    gpus.down = own("count(max by (node) (slurm_node_out_since_seconds))")?;
    gpus.idle = idle(&prometheus)?;
    Ok(gpus)
}

/// Each source's GPUs. One that does not answer is named in `failures`, and is there as one with a
/// node out where it is the site's own.
pub fn gpus_now(
    sources: &[Source],
    failures: &mut Vec<String>,
    idle: &dyn Fn(&Prometheus) -> Result<Vec<Json>, Error>,
) -> IndexMap<String, Gpus> {
    let mut out = IndexMap::new();
    for source in sources {
        match gpus_of(source, idle) {
            Ok(gpus) => drop(out.insert(source.name.clone(), gpus)),
            Err(why) => {
                failures.push(format!("{}: {why}", source.name));
                if source.matching.is_empty() {
                    let silent = Gpus {
                        down: 1,
                        ..Gpus::default()
                    };
                    out.insert(source.name.clone(), silent);
                }
            }
        }
    }
    out
}

/// A filesystem of a source.
#[derive(Debug, Clone)]
pub struct Disk {
    pub source: String,
    pub mount: String,
    /// SSD, HDD or "other".
    pub kind: &'static str,
    pub size: f64,
    pub used: f64,
}

impl Disk {
    /// How full it is, 0 for one without a size.
    fn part(&self) -> f64 {
        if self.size == 0.0 {
            0.0
        } else {
            self.used / self.size
        }
    }
}

fn label<'a>(sample: &'a Json, name: &str) -> &'a str {
    sample.dig(&["metric", name]).text()
}

fn disks_of(source: &Source, mounts: &str, at: At) -> Result<Vec<Disk>, Error> {
    let prometheus = source.client(ANSWER);
    let select = format!("{{mountpoint=~\"{mounts}\", fstype!~\"{PSEUDO}\"}}");
    let by_mount = |metric: &str| {
        prometheus.query(
            &format!("max by (device, mountpoint) ({metric}{select})"),
            at,
        )
    };
    let mut sizes = by_mount("node_filesystem_size_bytes")?;
    let free = by_mount("node_filesystem_avail_bytes")?;
    let disks = prometheus.query("max by (device, rotational) (node_disk_info)", at)?;
    let mut kinds = by_disk(&disks);
    // Linux sees a RAID controller's volume as one disk and calls it rotational whatever it is of.
    kinds.extend(raid_media(&prometheus, at)?);
    sizes.sort_by(|a, b| label(a, "mountpoint").cmp(label(b, "mountpoint")));
    let mut seen = BTreeSet::new();
    let mut out = Vec::new();
    for sample in &sizes {
        let (device, mount) = (label(sample, "device"), label(sample, "mountpoint"));
        // A bind mount of the same is not counted twice.
        if !seen.insert(device) {
            continue;
        }
        let size = value(sample).unwrap_or(0.0);
        let mut left = free.iter().rev();
        let left = left
            .find(|other| label(other, "device") == device && label(other, "mountpoint") == mount);
        out.push(Disk {
            source: source.name.clone(),
            mount: mount.to_owned(),
            kind: kinds.get(disk_of(device)).copied().unwrap_or(media::OTHER),
            size,
            used: size - left.and_then(value).unwrap_or(size),
        });
    }
    Ok(out)
}

/// The filesystems of the site's own sources whose mount point a pattern matches, one a device.
pub fn collect_disks(
    sources: &[Source],
    mounts: &str,
    failures: &mut Vec<String>,
    at: At,
) -> Vec<Disk> {
    let mut out = Vec::new();
    for source in own(sources) {
        match disks_of(source, mounts, at) {
            Ok(disks) => out.extend(disks),
            Err(why) => failures.push(format!("{}: {why}", source.name)),
        }
    }
    out
}

/// What people hold on the mounts, the largest first, by source and mount.
pub type People = IndexMap<(String, String), Vec<(String, f64)>>;

/// Who holds how much on each mount of the disks, from its server's quota accounting: the people
/// named, or every user without any.
pub fn collect_people(
    sources: &[Source],
    disks: &[Disk],
    names: &BTreeSet<String>,
    failures: &mut Vec<String>,
    at: At,
) -> People {
    let mut out = People::new();
    for source in own(sources) {
        let mounts: Vec<&Disk> = disks
            .iter()
            .filter(|disk| disk.source == source.name)
            .collect();
        if mounts.is_empty() {
            continue;
        }
        let expression = "max by (filesystem, user) (disk_quota_used_bytes)";
        let samples = match source.client(ANSWER).query(expression, at) {
            Ok(samples) => samples,
            Err(why) => {
                failures.push(format!("{}: {why}", source.name));
                continue;
            }
        };
        for disk in mounts {
            let mut held: Vec<(String, f64)> = samples
                .iter()
                .filter(|sample| label(sample, "filesystem") == disk.mount)
                .map(|sample| {
                    (
                        label(sample, "user").to_owned(),
                        value(sample).unwrap_or(0.0),
                    )
                })
                .filter(|(user, used)| *used > 0.0 && (names.is_empty() || names.contains(user)))
                .collect();
            held.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
            out.insert((source.name.clone(), disk.mount.clone()), held);
        }
    }
    out
}

/// Why the users of a mount add up to more than is used on it, where they do: files made by copying
/// share their blocks, and the quota counts them whole for each. "" where none does.
pub fn shared_note(sources: &[Source], disks: &[Disk], people: &People) -> String {
    let shared = |disk: &&Disk| {
        let held = people.get(&(disk.source.clone(), disk.mount.clone()));
        let mut total = 0.0;
        for (_, used) in held.into_iter().flatten() {
            total += used;
        }
        total > disk.used && disk.used > 0.0
    };
    let mut places: Vec<String> = Vec::new();
    for source in own(sources) {
        let mine = disks.iter().filter(|disk| disk.source == source.name);
        places.extend(
            mine.filter(shared)
                .map(|disk| format!("{}:{}", disk.source, disk.mount)),
        );
    }
    if places.is_empty() {
        return String::new();
    }
    let places = places.join(", ");
    format!(
        "{places}: copies of a file share its space there, but each counts in full for its owner."
    )
}

/// A part of a whole in percent, "-" of nothing.
pub fn share(used: f64, total: f64) -> String {
    if total == 0.0 {
        "-".to_owned()
    } else {
        format!("{:.0}%", used / total * 100.0)
    }
}

/// The mount filled the most, as a notification says it.
pub fn fullest<'a>(disks: impl IntoIterator<Item = &'a Disk>) -> String {
    let mut most: Option<&Disk> = None;
    for disk in disks {
        if most.is_none_or(|most| disk.part() > most.part()) {
            most = Some(disk);
        }
    }
    most.map_or_else(
        || "no figures".to_owned(),
        |disk| format!("{} {}", disk.mount, share(disk.used, disk.size)),
    )
}
