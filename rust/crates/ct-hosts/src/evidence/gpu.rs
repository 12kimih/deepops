//! The GPUs of the host: the processes on them in no Slurm job, and each card's type.
//!
//! A card goes by its NVML index, the label the GPU alerts carry; the minor number of its device
//! file is another one where the driver probed the cards out of order.

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::Path;
use std::sync::LazyLock;

use ct_site::Site;
use ct_site::enforcement::Mode;
use ct_slurm::gres_conf;
use ct_sys::{output, procfs};
use ct_text::number::parse_int;
use ct_text::text::{all_digits, strip};
use indexmap::IndexMap;
use regex::Regex;

use super::answers::Answers;
use super::config::Config;
use super::outside::{self, OUTSIDE_AFTER, People, Row, in_no_job};
use super::{Moment, Report};
use crate::docker::{self, Container};
use crate::forbidden::Labels;
use crate::host::{self, filled, name_of};
use crate::{ask, fixed};

pub(super) const RULE: &str = "gpu-outside-job";
const CARDS: &str = "driver/nvidia/gpus";
const PART: &str = "nvidia-smi";
static MINOR: LazyLock<Regex> = LazyLock::new(|| fixed(r"(?m)^Device Minor:\s*(\d+)"));

/// A process on a card in no Slurm job, one for each card it holds.
#[derive(Debug, Clone)]
pub(super) struct OnCard {
    device: String,
    pid: u32,
    uid: i64,
    command: String,
    bytes: i64,
}

impl Row for OnCard {
    fn pid(&self) -> u32 {
        self.pid
    }

    fn what(&self) -> String {
        format!("{} (pid {}) on a GPU in no job", self.command, self.pid)
    }
}

/// A process to list, whose it is with it.
#[derive(Debug, Clone)]
pub(super) struct Listed {
    row: OnCard,
    user: String,
    is_person: bool,
}

/// Whether the loaded NVIDIA driver lists a card, by its own files. A CPU node booted from the
/// GPU nodes' image has nvidia-smi and no card: asked, it fails.
fn has_cards(proc_root: &Path) -> bool {
    fs::read_dir(proc_root.join(CARDS)).is_ok_and(|mut cards| cards.next().is_some())
}

/// The comma-separated cells of a line, blanks around each left out, none missing.
fn cells<const N: usize>(line: &str, split: impl Fn(&str) -> Vec<String>) -> [String; N] {
    let mut found = split(line).into_iter();
    std::array::from_fn(|_| {
        found
            .next()
            .map(|cell| strip(&cell).to_owned())
            .unwrap_or_default()
    })
}

fn devices(config: &Config, answers: &mut Answers) -> HashMap<String, String> {
    let argv = [
        &config.nvidia_smi,
        "--query-gpu=uuid,index",
        "--format=csv,noheader",
    ];
    let text = answers.ask(&argv, PART).unwrap_or_default();
    filled(&text)
        .into_iter()
        .filter_map(
            |line| match line.split(',').map(strip).collect::<Vec<_>>().as_slice() {
                [uuid, index] if all_digits(index) => {
                    Some(((*uuid).to_owned(), format!("nvidia{index}")))
                }
                _ => None,
            },
        )
        .collect()
}

/// The processes on the cards that are in no Slurm job; none where nvidia-smi is not installed
/// or does not answer, or the driver lists no card.
fn processes(config: &Config, answers: &mut Answers) -> Vec<OnCard> {
    let proc_root = Path::new(&config.proc_root);
    if !ask::is_there(&config.nvidia_smi) || !has_cards(proc_root) {
        return Vec::new();
    }
    let argv = [
        &config.nvidia_smi,
        "--query-compute-apps=gpu_uuid,pid,used_memory",
        "--format=csv,noheader,nounits",
    ];
    let text = answers.ask(&argv, PART).unwrap_or_default();
    let rows = filled(&text);
    let devices = if rows.is_empty() {
        HashMap::new()
    } else {
        devices(config, answers)
    };
    rows.into_iter()
        .filter_map(|line| {
            let split = |line: &str| line.split(',').map(str::to_owned).collect();
            let [uuid, pid, used] = cells(line, split);
            let device = devices.get(&uuid)?.clone();
            let pid = pid.parse().ok()?;
            let found = in_no_job(proc_root, pid)?;
            // nvidia-smi gives MiB, or "[N/A]" where the driver cannot tell (some containers).
            let used = parse_int(&used).filter(|_| all_digits(&used)).unwrap_or(0);
            Some(OnCard {
                device,
                pid,
                uid: found.uid,
                command: found.command,
                bytes: used.saturating_mul(1 << 20),
            })
        })
        .collect()
}

/// The processes on the cards in no job, a person's ended on the config's mode: (the labels of
/// the ones ended, the ones to list). Where the mode is off a GPU in no job is how the host is
/// used: people's are listed alone, for the usage reports, and none is ended.
pub(super) fn enforce(
    config: &Config,
    answers: &mut Answers,
    people: &People,
    site: &Site,
    moment: Moment,
    report: &mut Report,
) -> (Vec<Labels>, Vec<Listed>) {
    let found = processes(config, answers);
    if config.gpu_outside == Mode::Off {
        report.info("host_evidence_gpu_outside_jobs_allowed", &[]);
        let mut listed = owned(found, people);
        listed.retain(|one| one.is_person);
        return (Vec::new(), listed);
    }
    let (mut ended, found) = end_containers(config, found, site, moment.now);
    let proc_root = Path::new(&config.proc_root);
    let barred = |pid| people.person(in_no_job(proc_root, pid)?.uid);
    let rule = (RULE, config.gpu_outside);
    let (gone, left) = outside::end(rule, found, barred, proc_root, moment.uptime);
    ended.extend(gone.into_iter().map(|(row, user)| labels(row, user)));
    (ended, owned(left, people))
}

fn labels(row: OnCard, user: String) -> Labels {
    vec![
        ("device", row.device),
        ("user", user),
        ("process", row.command),
    ]
}

fn owned(rows: Vec<OnCard>, people: &People) -> Vec<Listed> {
    rows.into_iter()
        .map(|row| {
            let person = people.person(row.uid);
            Listed {
                is_person: person.is_some(),
                user: person.unwrap_or_else(|| name_of(row.uid)),
                row,
            }
        })
        .collect()
}

/// Removes, on the config's mode, each person's container that holds a GPU process of the rows.
/// dockerd starts a container's processes as root or as whom the image names, so the process
/// does not say whose it is; the container does, and ending the process alone would let its
/// restart policy start it again. (The labels of the ones ended, the rows left).
fn end_containers(
    config: &Config,
    found: Vec<OnCard>,
    site: &Site,
    now: f64,
) -> (Vec<Labels>, Vec<OnCard>) {
    let mut held: IndexMap<String, Vec<OnCard>> = IndexMap::new();
    for row in &found {
        let cgroup = host::of(Path::new(&config.proc_root), row.pid, "cgroup").unwrap_or_default();
        if let Some(id) = docker::holding(&cgroup) {
            held.entry(id.to_owned()).or_default().push(row.clone());
        }
    }
    let Some(docker) = config.docker.as_ref().filter(|_| !held.is_empty()) else {
        return (Vec::new(), found);
    };
    let mut containers = match docker::listed(&docker.socket) {
        Ok(listed) => listed.unwrap_or_default(),
        Err(error) => {
            output::say(&format!("docker: {error}"));
            return (Vec::new(), found);
        }
    };
    containers.retain(|container| held.contains_key(&container.id));
    let people = People::new(config.people.unwrap_or((1, 0)), site, &config.subuid);
    let homes = docker::homes(&containers, people.as_people());
    let owners: Vec<(String, String)> = containers
        .iter()
        .map(|container: &Container| (container.id.clone(), container.owner(&homes).to_owned()))
        .collect();
    let rule = (RULE, config.gpu_outside);
    let before = now - OUTSIDE_AFTER;
    let (left, _) = docker::remove_outside(docker, rule, containers, before, &homes);
    let mut ended = Vec::new();
    let mut gone = Vec::new();
    for (id, user) in owners {
        if left.iter().any(|container| container.id == id) {
            continue;
        }
        for row in held.swap_remove(&id).unwrap_or_default() {
            gone.push(row.pid);
            ended.push(labels(row, user.clone()));
        }
    }
    let mut rows = found;
    rows.retain(|row| !gone.contains(&row.pid));
    (ended, rows)
}

/// The GPU memory of the processes left, summed per card, user and command.
pub(super) fn list(left: &[Listed], report: &mut Report) {
    let mut sums: BTreeMap<[&str; 4], i64> = BTreeMap::new();
    for one in left {
        let owner = if one.is_person { "person" } else { "system" };
        let key = [one.row.device.as_str(), &one.user, &one.row.command, owner];
        let sum = sums.entry(key).or_default();
        *sum = sum.saturating_add(one.row.bytes);
    }
    for ([device, user, process, owner], bytes) in sums {
        let labels = [
            ("device", device),
            ("user", user),
            ("process", process),
            ("owner", owner),
        ];
        report.put("host_evidence_gpu_process_bytes", &labels, bytes);
    }
}

/// A PCI address as the driver's /proc directory spells it: nvidia-smi's "00000000:1B:00.0" is
/// "0000:1b:00.0".
fn bus_id(text: &str) -> String {
    let (domain, rest) = strip(text).split_once(':').unwrap_or_default();
    match u32::from_str_radix(domain, 16) {
        Ok(domain) if !rest.is_empty() => format!("{domain:04x}:{}", rest.to_lowercase()),
        _ => String::new(),
    }
}

/// Each card's type as Slurm names it, from the gres.conf Slurm reads here: the Type of the
/// node's line whose File names the card's device minor, else the Type `AutoDetect` gives the
/// card's NVML name, "" where neither does. Slurm's own rule read, not `slurmd -G` run: that
/// sets up Slurm's cgroups for itself, and fails inside a service.
pub(super) fn types(config: &Config, answers: &mut Answers, report: &mut Report) {
    let proc_root = Path::new(&config.proc_root);
    let Some(gres) = config.gres.as_ref().filter(|_| has_cards(proc_root)) else {
        return;
    };
    let path = gres_conf::path(Path::new(&gres.directory));
    let text = procfs::read(&path).unwrap_or_default();
    let (lines, autodetect) = gres_conf::node_lines(&text, &gres.node);
    let mut by_file: HashMap<String, String> = HashMap::new();
    let mut detected: Vec<String> = Vec::new();
    for line in lines {
        let of = |name: &str| {
            let own = line.iter().rfind(|(key, _)| key.to_lowercase() == name);
            own.map(|(_, value)| value.as_str()).unwrap_or_default()
        };
        let (kind, files) = (of("type"), of("file"));
        if of("name") != "gpu" || kind.is_empty() {
            continue;
        }
        if !files.is_empty() {
            // A list that is no list names no card.
            let files = gres_conf::files(files).unwrap_or_default();
            by_file.extend(files.into_iter().map(|file| (file, kind.to_owned())));
        } else if autodetect != "off" {
            detected.push(kind.to_owned());
        }
    }
    let detected: Vec<&str> = detected.iter().map(String::as_str).collect();
    let argv = [
        &config.nvidia_smi,
        "--query-gpu=index,pci.bus_id,name",
        "--format=csv,noheader",
    ];
    let text = answers.ask(&argv, PART).unwrap_or_default();
    for card in filled(&text) {
        let split = |line: &str| line.splitn(3, ',').map(str::to_owned).collect();
        let [index, bus, name] = cells(card, split);
        if !all_digits(&index) {
            continue;
        }
        let info = proc_root.join(CARDS).join(bus_id(&bus)).join("information");
        let info = procfs::read(&info).unwrap_or_default();
        let minor = MINOR.captures(&info).and_then(|found| found.get(1));
        let named = minor.and_then(|minor| by_file.get(&format!("/dev/nvidia{}", minor.as_str())));
        let kind = match named {
            Some(kind) => kind,
            None => gres_conf::autodetect_type(&name, &detected),
        };
        let device = format!("nvidia{index}");
        report.info(
            "host_evidence_gpu_type",
            &[("device", &device), ("gpu_type", kind)],
        );
    }
}
