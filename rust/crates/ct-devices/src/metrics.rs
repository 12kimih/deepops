//! metrics: GPU allocation from Slurm as Prometheus metrics, for `node_exporter`.
//!
//! Slurm's own exporters report jobs and nodes, not which GPU each job holds. No label has a
//! name the scrape attaches itself (`job`, `instance`, `host`), hence `node` and `job_id`; no
//! series has a name slurmctld serves, or every sum would count it twice. On a failure of
//! Slurm's the old file stays, whose own timestamp shows how old it is.

use std::collections::BTreeSet;
use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::line;
use ct_queue::quota::Teams;
use ct_site::Site;
use ct_slurm::jobs::{self, Cores, Defaults, Judged, Select};
use ct_slurm::order::SiteOrder;
use ct_slurm::read::num;
use ct_slurm::states::{JobState, NodeState, node_reason};
use ct_slurm::{Kind, Reply, Slurm, gres, gres_conf, placing};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, time};
use ct_text::Json;
use ct_text::number::{float_repr, parse_int};
use ct_text::text::{all_digits, lines, of_file, partition};
use indexmap::IndexMap;

use crate::said::head;

const NAME: &str = "metrics";
const USAGE: &str =
    "usage: metrics [--max-age SECONDS] PATH  (a node_exporter textfile, e.g. .../slurm-gpu.prom)";
/// The age past which the data is stale when no --max-age is given: five runs of the default
/// timer of a minute.
const MAX_AGE: i64 = 300;
/// How much of a reason, which is free text, a label holds.
const REASON_LENGTH: usize = 80;
/// Flags of a node Slurm itself is rebooting, powering or holding for a maintenance reservation.
const PLANNED: [&str; 6] = [
    "REBOOT_REQUESTED",
    "REBOOT_ISSUED",
    "MAINTENANCE",
    "POWERING_DOWN",
    "POWERED_DOWN",
    "POWERING_UP",
];
/// How a reason begins that slurmctld or slurmd sets by itself: nobody decided the node should
/// be out.
const FAULTS: [&str; 12] = [
    "Not responding",
    "Node unexpectedly rebooted",
    "reboot timed out",
    "batch job complete failure",
    "Kill task failed",
    "Prolog error",
    "Epilog error",
    "Duplicate jobid",
    "Low RealMemory",
    "Low TmpDisk",
    "Low CPUs",
    "Low socket",
];

/// What of the accounting database the site declares: its word there, and sacctmgr's for it.
const DECLARED: [(&str, &str, &str); 3] = [
    ("qos", "qos", "Name"),
    ("accounts", "account", "Account"),
    ("clusters", "cluster", "Cluster"),
];

pub(crate) fn main(words: &[String]) -> ExitCode {
    let (max_age, path) = match words {
        [flag, age, path] if flag == "--max-age" => (
            Some(age)
                .filter(|age| all_digits(age))
                .and_then(|age| parse_int(age))
                .filter(|&age| age > 0),
            path,
        ),
        [path] => (Some(MAX_AGE), path),
        _ => return usage(),
    };
    let Some(max_age) = max_age.filter(|_| !path.starts_with('-')) else {
        return usage();
    };
    run_main(NAME, || {
        files::write_atomic(Path::new(path), &measured(max_age)?, 0o644)?;
        Ok(OK)
    })
}

fn usage() -> ExitCode {
    output::say(USAGE);
    ExitCode::from(CANNOT_RUN)
}

/// The whole file, from what Slurm says now.
fn measured(max_age: i64) -> Result<String, Failure> {
    let slurm = Slurm::from_env();
    let (jobs, nodes) = (slurm.load(Kind::JobsDetail)?, slurm.load(Kind::Nodes)?);
    let limits = if placing::needs_limits(&jobs) {
        slurm.load(Kind::Partitions)?
    } else {
        Reply::default()
    };
    let ordered = nvml_order(&read_gres_conf()?);
    let mut file = Textfile::default();
    file.of_cluster(&jobs, &nodes, &limits, max_age, ordered);
    let site = Site::load();
    file.undeclared(&slurm, site.get("accounting"));
    file.user_teams(&slurm, &site);
    let policy = site.get("submit_policy");
    let judged = Judged {
        gpu_jobs: policy.get("gpu_jobs_use_defaults").truthy(),
        cpu_jobs: policy.get("cpu_jobs_use_default_memory").truthy(),
    };
    // Without either people size their jobs themselves.
    if judged.gpu_jobs || judged.cpu_jobs {
        let partitions = slurm.run(&["scontrol", "--all", "show", "partition", "-o"])?;
        let config = slurm.load(Kind::Config)?;
        let cores = Cores::of(&nodes, Select::of(Some(&config)));
        let cluster = Defaults::of_cluster(Some(&config));
        let defaults = jobs::partition_defaults(&partitions)
            .into_iter()
            .map(|(name, own)| (name, own.over(cluster)))
            .collect();
        file.off_default(&jobs, &cores, &defaults, judged);
    }
    Ok(file.0)
}

/// Why a node that is down or drained is out; None for a node in service.
fn out_kind(state: &NodeState, reason: &str) -> Option<&'static str> {
    let down = ["down", "error", "fail", "unknown"].contains(&state.base().as_str());
    if !down && !state.draining() {
        return None;
    }
    let reason = node_reason(reason);
    Some(
        if state
            .flags()
            .iter()
            .any(|flag| PLANNED.contains(&flag.as_str()))
        {
            "planned"
        } else if reason.starts_with("gpu-diag: ") {
            "diag"
        } else if down {
            "down"
        } else if is_fault(reason) {
            "fault"
        } else {
            // Someone drained it.
            "hand"
        },
    )
}

/// Whether Slurm or the health check set a reason by itself. NHC heads its notes "NHC: ".
fn is_fault(reason: &str) -> bool {
    let word = |c: char| c.is_alphanumeric() || c == '_';
    let first_line = reason.split('\n').next().unwrap_or_default();
    reason
        .strip_prefix("NHC")
        .is_some_and(|rest| !rest.starts_with(word))
        || FAULTS.iter().any(|fault| reason.starts_with(fault))
        || first_line.contains("count reported lower")
}

/// The gres.conf Slurm reads here, "" without one.
fn read_gres_conf() -> Result<String, Failure> {
    let path = gres_conf::path(Path::new(placing::SLURM_DIR));
    match fs::read(&path) {
        // Of one that is no UTF-8 the order is not known.
        Ok(bytes) => Ok(of_file(bytes).unwrap_or_default()),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(String::new()),
        Err(error) => Err(Failure::file(path, error)),
    }
}

/// Whether slurmd numbers each node's GPUs in NVML's order: with AutoDetect=nvml for every node
/// its last sort is by the links NVML gives each GPU (`_sort_gpu_by_links_order` of
/// `gres_gpu.c`), else by device file. A node line with an `AutoDetect` of its own leaves the
/// order unknown.
fn nvml_order(conf: &str) -> bool {
    let mut found = false;
    for line in lines(conf) {
        let line = partition(line, "#").0.to_lowercase();
        let detect = settings(&line, "autodetect")
            .map(|value| {
                ct_text::text::words(value)
                    .first()
                    .copied()
                    .unwrap_or_default()
            })
            .find(|value| !value.is_empty());
        if let Some(detect) = detect {
            if settings(&line, "nodename").next().is_some() {
                return false;
            }
            found = detect == "nvml";
        }
    }
    found
}

/// What follows the equal sign after each place a line has the name as a word.
fn settings<'l>(line: &'l str, name: &'l str) -> impl Iterator<Item = &'l str> {
    line.match_indices(name).filter_map(move |(at, _)| {
        let before = line.get(..at)?.chars().next_back();
        let rest = ct_text::text::lstrip(line.get(at + name.len()..)?).strip_prefix('=')?;
        let within = before.is_some_and(|c| c.is_alphanumeric() || c == '_');
        (!within).then_some(rest)
    })
}

/// The metrics as they are written, family by family.
#[derive(Default)]
struct Textfile(String);

/// The labels of a series of one job.
fn job_labels(job: &Json) -> Vec<(&'static str, String)> {
    let text = |key| job.get(key).text().to_owned();
    vec![
        ("user", text("user_name")),
        ("account", text("account")),
        ("partition", text("partition")),
        ("qos", text("qos")),
        ("job_id", jobs::label(job)),
    ]
}

impl Textfile {
    fn family(&mut self, name: &str, help: &str) {
        let lines = ["# HELP ", name, " ", help, "\n# TYPE ", name, " gauge\n"];
        self.0.extend(lines);
    }

    fn series<V: AsRef<str>>(&mut self, name: &str, labels: &[(&str, V)], value: &str) {
        self.0 += &line(name, labels, value);
        self.0.push('\n');
    }

    /// Each `QoS`, account and cluster of the accounting database that the site's files do not
    /// declare. None where the database does not answer, which has an alert of its own, or where
    /// no file declares them.
    fn undeclared(&mut self, slurm: &Slurm, declared: &Json) {
        const NAME: &str = "slurm_accounting_undeclared";
        if !declared.truthy() {
            return;
        }
        let mut found = Vec::new();
        for (key, kind, column) in DECLARED {
            let format = format!("format={column}");
            let Ok(names) = slurm.run(&["sacctmgr", "-nP", "show", kind, &format]) else {
                return;
            };
            let names: BTreeSet<&str> = names.split_whitespace().collect();
            let own = declared.get(key).items();
            let missing = names
                .iter()
                .filter(|&&name| !own.is_empty() && !own.iter().any(|own| own.text() == name));
            found.extend(
                missing.map(|name| [("kind", kind.to_owned()), ("name", (*name).to_owned())]),
            );
        }
        self.family(
            NAME,
            "1 for a QoS, account or cluster in Slurm's accounting that no file declares.",
        );
        for labels in &found {
            self.series(NAME, labels, "1");
        }
    }

    /// Whose GPU quota each person's jobs count against. None on a cluster without teams, or where
    /// the database does not answer (an alert of its own).
    fn user_teams(&mut self, slurm: &Slurm, site: &Site) {
        const NAME: &str = "slurm_user_teams";
        let Ok(associations) = slurm.load(Kind::Associations) else {
            return;
        };
        let Ok(qos) = slurm.load(Kind::Qos) else {
            return;
        };
        let order = SiteOrder::of(site);
        let teams = Teams::of(Some(&associations), Some(&qos), None, &order);
        let people = teams.people();
        if people.is_empty() {
            return;
        }
        self.family(
            NAME,
            "1 for each person whose jobs count against a team's GPU quota.",
        );
        for (user, teams) in people {
            let labels = [("user", user.to_owned()), ("teams", teams.join(", "))];
            self.series(NAME, &labels, "1");
        }
    }

    /// A family of one series without labels.
    fn single(&mut self, name: &str, help: &str, value: i64) {
        self.family(name, help);
        self.series::<&str>(name, &[], &value.to_string());
    }

    /// A series for each node with a figure.
    fn nodes(&mut self, name: &str, nodes: &Reply, figure: impl Fn(&Json) -> Option<bool>) {
        for node in nodes.records() {
            if let Some(on) = figure(node) {
                let value = if on { "1" } else { "0" };
                self.series(name, &[("node", node.get("name").text())], value);
            }
        }
    }

    /// `limits`: the partitions, where a job waits for the CPUs they leave it.
    fn of_cluster(
        &mut self,
        jobs: &Reply,
        nodes: &Reply,
        limits: &Reply,
        max_age: i64,
        nvml_order: bool,
    ) {
        self.single(
            "slurm_metrics_updated_timestamp_seconds",
            "When this data was read from Slurm.",
            time::seconds_now(),
        );
        self.single(
            "slurm_metrics_max_age_seconds",
            "How old this data may grow before it is stale.",
            max_age,
        );
        self.jobs(jobs, limits);
        self.family(
            "slurm_gpu_configured",
            "GPUs configured on a node, by type.",
        );
        for node in nodes.records() {
            let mut kinds: Vec<_> = gres::node_gpus(node.get("gres").text())
                .into_iter()
                .collect();
            kinds.sort();
            for (kind, count) in kinds {
                let labels = [("node", node.get("name").text()), ("gpu_type", &kind)];
                self.series("slurm_gpu_configured", &labels, &count.to_string());
            }
        }
        self.family(
            "slurm_gpu_nvml_order",
            "1 when Slurm's GPU indexes on the node are NVML's, 0 when not known to be.",
        );
        self.nodes("slurm_gpu_nvml_order", nodes, |node| {
            let any = !gres::node_gpus(node.get("gres").text()).is_empty();
            any.then_some(nvml_order)
        });
        self.states(nodes);
    }

    fn jobs(&mut self, jobs: &Reply, limits: &Reply) {
        self.family("slurm_gpu_allocated", "1 for each GPU a job holds.");
        for job in jobs.records() {
            if !JobState::of(job.get("job_state")).holds() {
                continue;
            }
            for held in gres::of_job(job) {
                let mut labels = vec![
                    ("node", held.host),
                    ("gpu", held.index.to_string()),
                    ("gpu_type", held.kind),
                ];
                labels.extend(job_labels(job));
                self.series("slurm_gpu_allocated", &labels, "1");
            }
        }
        self.family(
            "slurm_job_unrunnable",
            "Since when a job Slurm judged never to run waits (its submit time).",
        );
        let never = |job: &&Json| placing::unrunnable(job, limits.records());
        for job in jobs.records().iter().filter(never) {
            let since = num(job.get("submit_time")).unwrap_or(0);
            self.series("slurm_job_unrunnable", &job_labels(job), &since.to_string());
        }
        let waiting: Vec<(i64, i64)> = jobs.records().iter().filter_map(jobs::waiting).collect();
        self.single(
            "slurm_waiting_jobs",
            "Jobs waiting, each task of an array one.",
            waiting.iter().map(|(jobs, _)| jobs).sum(),
        );
        self.single(
            "slurm_waiting_gpus",
            "GPUs the waiting jobs ask for.",
            waiting.iter().map(|(_, gpus)| gpus).sum(),
        );
    }

    fn states(&mut self, nodes: &Reply) {
        self.family(
            "slurm_node_out_since_seconds",
            "Since when a node is down or drained, with Slurm's reason.",
        );
        // The reason is a label only here, where a series lasts as long as the outage.
        for node in nodes.records() {
            let reason = node.get("reason").text();
            let state = NodeState::of(node.get("state"));
            if let Some(kind) = out_kind(&state, reason) {
                let labels = [
                    ("node", node.get("name").text()),
                    ("kind", kind),
                    ("reason", head(reason, REASON_LENGTH)),
                ];
                let since = num(node.get("reason_changed_at")).unwrap_or(0);
                self.series("slurm_node_out_since_seconds", &labels, &since.to_string());
            }
        }
        self.family(
            "slurm_node_state",
            "Slurm's base state of a node, 1 for the current one.",
        );
        for node in nodes.records() {
            let state = NodeState::of(node.get("state")).base();
            let labels = [("node", node.get("name").text()), ("state", &state)];
            self.series("slurm_node_state", &labels, "1");
        }
        self.family("slurm_node_drain", "1 when the node's drain flag is set.");
        self.nodes("slurm_node_drain", nodes, |node| {
            Some(NodeState::of(node.get("state")).draining())
        });
        self.family(
            "slurm_node_schedulable",
            "1 when a new job can start on the node.",
        );
        self.nodes("slurm_node_schedulable", nodes, |node| {
            Some(NodeState::of(node.get("state")).open())
        });
    }

    /// What of each job is not its partitions' default. One submitted before the policy that sizes
    /// them was written is of an earlier one, and is told so. So is one that was requeued: it has a
    /// new submit time and the size it was first submitted with.
    fn off_default(
        &mut self,
        jobs: &Reply,
        cores: &Cores<'_>,
        defaults: &IndexMap<String, Defaults>,
        judged: Judged,
    ) {
        const FAMILY: &str = "slurm_job_off_default";
        self.family(
            FAMILY,
            "The share of its default CPUs or memory a job has, where not all of it.",
        );
        let since = placing::policy_since().unwrap_or(0.0);
        for job in jobs.records() {
            let policy = if placing::of_before(job, since) {
                "earlier"
            } else {
                "current"
            };
            let off = jobs::off_default(job, defaults, cores, judged);
            for (what, share) in [("cpu", off.cpu), ("memory", off.memory)] {
                if let Some(share) = share {
                    let mut labels = job_labels(job);
                    labels.push(("what", what.to_owned()));
                    labels.push(("policy", policy.to_owned()));
                    self.series(FAMILY, &labels, &float_repr(share));
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reason_slurm_sets_is_a_fault_and_a_persons_is_not() {
        for reason in [
            "NHC: x",
            "NHC",
            "Low TmpDisk",
            "gres/gpu count reported lower (7 < 8)",
        ] {
            assert!(is_fault(reason), "{reason}");
        }
        for reason in ["NHCx", "Low spirits", "\nx count reported lower", "disk"] {
            assert!(!is_fault(reason), "{reason}");
        }
    }

    #[test]
    fn a_node_with_a_detection_of_its_own_leaves_the_order_unknown() {
        assert!(nvml_order("autodetect = NVML # found\n"));
        assert!(!nvml_order("AutoDetect=nvml\nNodeName=a AutoDetect=nvml\n"));
        assert!(!nvml_order("xAutoDetect=nvml\n#AutoDetect=nvml\n"));
    }
}
