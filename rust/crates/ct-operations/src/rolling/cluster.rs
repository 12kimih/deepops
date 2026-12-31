//! What a step reads of Slurm, and the reboot it asks of it.

use ct_slurm::acting::{On, address};
use ct_slurm::hosts::hostnames;
use ct_slurm::jobs::job_ends;
use ct_slurm::read::num;
use ct_slurm::states::{JobState, NodeState};
use ct_slurm::{Error, Kind, Slurm};
use ct_text::Json;
use ct_text::number::{float, parse_int};
use ct_text::text::{lines, strip};
use indexmap::IndexMap;

use super::config::Config;

/// The flags of a node Slurm is still taking through its reboot.
const REBOOTING: [&str; 2] = ["REBOOT_REQUESTED", "REBOOT_ISSUED"];
/// The flags that, once a node is back, mean it did not return to service.
const NOT_BACK: [&str; 6] = ["DRAIN", "DRAINED", "DRAINING", "DOWN", "FAIL", "FAILING"];
/// What slurmctld adds to the reason of a node that has not registered within its
/// `ResumeTimeout` of the reboot.
const TIMED_OUT: &str = "reboot timed out";

/// A node as Slurm has it.
#[derive(Debug, Clone)]
pub(super) struct Node {
    state: NodeState,
    pub(super) reason: String,
    /// When it last booted, in seconds since 1970; 0 where Slurm does not say.
    booted: i64,
}

impl Node {
    fn of(record: &Json) -> Self {
        Node {
            state: NodeState::of(record.get("state")),
            reason: record.get("reason").text().to_owned(),
            booted: num(record.get("boot_time")).unwrap_or(0),
        }
    }

    /// One that is in the round and that Slurm has no record of.
    pub(super) fn unknown() -> Self {
        Node {
            state: NodeState::of(&Json::Str("DOWN".to_owned())),
            reason: NOT_SLURMS.to_owned(),
            booted: 0,
        }
    }

    fn has_any(&self, flags: &[&str]) -> bool {
        let mut own = self.state.flags().iter();
        own.any(|flag| flags.contains(&flag.as_str()))
    }

    pub(super) fn is_rebooting(&self) -> bool {
        self.has_any(&REBOOTING)
    }

    pub(super) fn booted_after(&self, time: f64) -> bool {
        float(self.booted) > time
    }

    /// Whether it is in service, with no reboot under way.
    pub(super) fn is_back(&self) -> bool {
        !self.has_any(&NOT_BACK) && !self.is_rebooting()
    }

    fn state_or_reason(&self) -> String {
        if self.reason.is_empty() {
            self.state.full()
        } else {
            self.reason.clone()
        }
    }

    /// Why it is not one to ask a reboot of now: closed to new jobs, or already rebooting.
    pub(super) fn out_of_service(&self) -> Option<String> {
        (!self.state.open() || self.is_rebooting()).then(|| self.state_or_reason())
    }

    /// Why it did not come back as asked, None where it may still; `own` begins the reason of
    /// the round's reboots.
    pub(super) fn gone_wrong(&self, booted: bool, own: &str) -> Option<String> {
        // Rebooting: Slurm still waits for its jobs, or has it on its way.
        if self.is_rebooting() || (booted && self.is_back()) {
            return None;
        }
        if self.reason.contains(TIMED_OUT) {
            let reason = &self.reason;
            return Some(format!(
                "{reason}: it did not register again within ResumeTimeout"
            ));
        }
        // Back, and its health check not run yet: Slurm resumes it.
        if booted && self.reason.starts_with(own) {
            return None;
        }
        if !booted && !self.has_any(&NOT_BACK) {
            return Some("in service again without having rebooted".to_owned());
        }
        Some(self.state_or_reason())
    }
}

/// Why a node is not one of the cluster's.
pub(super) const NOT_SLURMS: &str = "not a node Slurm knows";

/// Every node by its name.
pub(super) fn nodes(slurm: &Slurm) -> Result<IndexMap<String, Node>, Error> {
    let records = slurm.load(Kind::Nodes)?.into_records();
    Ok(records
        .map(|record| (record.get("name").text().to_owned(), Node::of(&record)))
        .collect())
}

/// Asks for a reboot of a node once it is empty: Slurm drains it, waits for its jobs, runs its
/// `RebootProgram` and puts it back.
pub(super) fn reboot(slurm: &Slurm, node: &str, reason: &str) -> Result<(), Error> {
    let reason = format!("reason={reason}");
    slurm
        .run(&[
            "scontrol",
            "reboot",
            "ASAP",
            "nextstate=RESUME",
            &reason,
            node,
        ])
        .map(drop)
}

/// The jobs on the nodes, as a round sees them.
pub(super) struct Jobs {
    /// When each node's last job that is waited for ends; None for never.
    pub(super) ends: IndexMap<String, Option<i64>>,
    /// The others: each node's jobs of a QoS that is not waited for, which Slurm can start again.
    back: IndexMap<String, Vec<String>>,
}

impl Jobs {
    pub(super) fn read(slurm: &Slurm, requeue: &[String]) -> Result<Self, Error> {
        let reply = slurm.load(Kind::Jobs)?;
        let gives_way = |job: &&Json| {
            let qos = job.get("qos").text();
            requeue.iter().any(|name| name == qos)
                && job.get("requeue").truthy()
                && job.get("batch_flag").truthy()
                // Its other parts are on other nodes, and go back with it.
                && num(job.get("het_job_id")).unwrap_or(0) == 0
        };
        let (back, waited): (Vec<&Json>, Vec<&Json>) = reply.records().iter().partition(gives_way);
        let mut jobs = Jobs {
            ends: job_ends(waited),
            back: IndexMap::new(),
        };
        let holding = |job: &&Json| JobState::of(job.get("job_state")).holds();
        for job in back.into_iter().filter(holding) {
            let named = address(job, On::Running)?;
            for node in hostnames(job.get("nodes").text()) {
                jobs.back.entry(node).or_default().push(named.clone());
            }
        }
        Ok(jobs)
    }

    /// The jobs to requeue on a node: none while another is waited for, their GPUs would idle
    /// beside it.
    fn to_requeue(&self, node: &str) -> &[String] {
        let back = self
            .back
            .get(node)
            .filter(|_| !self.ends.contains_key(node));
        back.map_or(&[], Vec::as_slice)
    }
}

/// Requeues the jobs of a node that a round does not wait for, once no other is left on it; what
/// it did, or that Slurm refused, which the next step asks again.
pub(super) fn clear(
    slurm: &Slurm,
    node: &str,
    requeue: &[String],
) -> Result<Option<String>, Error> {
    if requeue.is_empty() {
        return Ok(None);
    }
    let jobs = Jobs::read(slurm, requeue)?;
    let ids = jobs.to_requeue(node);
    if ids.is_empty() {
        return Ok(None);
    }
    let named = ids.join(", ");
    Ok(Some(
        match slurm.run(&["scontrol", "requeue", &ids.join(",")]) {
            Ok(_) => format!("{node}: jobs {named} requeued"),
            Err(error) => format!("{node}: jobs {named} not requeued: {error}"),
        },
    ))
}

/// How slurmctld reboots a node.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
struct Settings {
    /// "" where none is set.
    program: String,
    /// Seconds a node has to register again; None for ever.
    timeout: Option<i64>,
}

impl Settings {
    /// Of `scontrol show config`.
    fn of(config: &str) -> Self {
        let mut settings = Settings {
            program: String::new(),
            timeout: Some(0),
        };
        for line in lines(config) {
            let Some((key, value)) = line.split_once('=') else {
                continue;
            };
            let value = strip(value);
            match strip(key) {
                "RebootProgram" if value == "(null)" => settings.program.clear(),
                "RebootProgram" => value.clone_into(&mut settings.program),
                "ResumeTimeout" => {
                    let word = value.split(' ').next().unwrap_or_default();
                    let whole = !word.is_empty() && word.chars().all(char::is_numeric);
                    settings.timeout = if word.to_uppercase() == "INFINITE" {
                        None
                    } else {
                        Some(parse_int(word).filter(|_| whole).unwrap_or(0))
                    };
                }
                _ => {}
            }
        }
        settings
    }
}

/// Why the round may not ask Slurm for a reboot; nothing where it may. With another program than
/// the config's each node would reboot without its upgrade, and be counted as done.
pub(super) fn unarmed(slurm: &Slurm, config: &Config) -> Result<Vec<String>, Error> {
    let settings = Settings::of(&slurm.run(&["scontrol", "show", "config"])?);
    let wanted = &config.reboot_program;
    if wanted.is_empty() {
        return Ok(vec![
            "its config names no reboot_program: rerun playbooks/slurm-cluster/rolling-updates.yml"
                .to_owned(),
        ]);
    }
    let mut why = Vec::new();
    if settings.program != *wanted {
        let own = if settings.program.is_empty() {
            "unset"
        } else {
            &settings.program
        };
        why.push(format!(
            "slurmctld's RebootProgram is {own}, not {wanted}: each node would reboot without its upgrade"
        ));
    }
    let least = config.resume_timeout;
    if let Some(timeout) = settings.timeout.filter(|&timeout| timeout < least) {
        why.push(format!(
            "slurmctld's ResumeTimeout is {timeout} s, less than the {least} s the upgrade and the \
             reboot may take: a node still upgrading would be marked DOWN"
        ));
    }
    Ok(why)
}
