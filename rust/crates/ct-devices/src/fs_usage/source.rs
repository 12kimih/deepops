//! Who a cgroup's counts are of: a job, a login, a service, or anything else.

use std::cell::OnceCell;
use std::collections::HashMap;

use ct_slurm::cgroup::{Place, classify, owner};
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::number::parse_int;
use ct_text::text::all_digits;
use indexmap::IndexMap;

use super::host::{Cgroups, Host, Mount};
use crate::accounts::Logins;
use crate::io_usage::listpids;

/// What is known of a job, "" for what is not yet.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub(super) struct Job {
    pub(super) id: String,
    pub(super) user: String,
    pub(super) account: String,
    pub(super) partition: String,
}

impl Job {
    pub(super) fn of(record: &Json) -> Self {
        let text = |key| record.get(key).text().to_owned();
        Job {
            id: text("job_id"),
            user: text("user"),
            account: text("account"),
            partition: text("partition"),
        }
    }

    pub(super) fn json(&self) -> Json {
        object([
            ("job_id", self.id.as_str().into()),
            ("user", self.user.as_str().into()),
            ("account", self.account.as_str().into()),
            ("partition", self.partition.as_str().into()),
        ])
    }
}

/// Whose a cgroup is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Source {
    /// A job, by its cgroup's name.
    Job(String),
    /// A person's sessions on this host, together.
    Login(String),
    /// A service, by its unit.
    System(String),
    /// Any other cgroup by its path, "" for one that went before it was seen.
    Other(String),
}

/// The names of a series' labels, in their order.
pub(super) const LABELS: [&str; 8] = [
    "scope",
    "cgroup",
    "job_id",
    "user",
    "account",
    "partition",
    "mountpoint",
    "fstype",
];

/// The key of a source's totals on a filesystem: the JSON list of its [`LABELS`].
pub(super) fn key(source: &Source, jobs: &IndexMap<String, Job>, mount: Mount) -> String {
    let none = Job::default();
    let (scope, cgroup, job) = match source {
        Source::Job(name) => (
            "job",
            name.as_str(),
            jobs.get(name).cloned().unwrap_or(none),
        ),
        Source::Login(user) => {
            let job = Job {
                user: user.clone(),
                ..none
            };
            ("login", "", job)
        }
        Source::System(unit) => ("system", unit.as_str(), none),
        Source::Other(path) => ("other", path.as_str(), none),
    };
    let labels = [
        scope.to_owned(),
        cgroup.to_owned(),
        job.id,
        job.user,
        job.account,
        job.partition,
        mount.point,
        mount.fstype,
    ];
    dumps(&labels.to_vec().into(), Style::default())
}

/// The jobs' records in the state file.
pub(super) fn jobs_json(jobs: &IndexMap<String, Job>) -> Json {
    let each = jobs.iter().map(|(name, job)| (name.as_str(), job.json()));
    Json::Map(each.collect::<Map>())
}

/// One look's questions to the host, Slurm asked at most once.
pub(super) struct Look<'h> {
    pub(super) host: &'h Host,
    pub(super) cgroups: &'h Cgroups,
    pids: OnceCell<HashMap<String, String>>,
}

impl<'h> Look<'h> {
    pub(super) fn new(host: &'h Host, cgroups: &'h Cgroups) -> Self {
        Look {
            host,
            cgroups,
            pids: OnceCell::new(),
        }
    }

    /// The job id of every process Slurm tracks here; none where it does not answer.
    fn pids(&self) -> Result<&HashMap<String, String>, Failure> {
        if let Some(pids) = self.pids.get() {
            return Ok(pids);
        }
        let pids = listpids::ask(super::NAME, &self.host.scontrol)?.unwrap_or_default();
        Ok(self.pids.get_or_init(|| pids))
    }

    /// Whose the cgroup of an id is; what is learned of a job is kept in its record.
    pub(super) fn source(
        &self,
        id: i64,
        jobs: &mut IndexMap<String, Job>,
        logins: &mut Logins,
    ) -> Result<Source, Failure> {
        let Some(path) = self.cgroups.get(&id) else {
            return Ok(Source::Other(String::new()));
        };
        if let Place::Job(names) = classify(&format!("0::/{path}\n"))
            && let Some(name) = names.into_iter().next()
        {
            let job = jobs.entry(name.clone()).or_default();
            if job.id.is_empty() || job.user.is_empty() {
                self.learn(path, job, logins)?;
            }
            return Ok(Source::Job(name));
        }
        let mut parts = path.split('/');
        Ok(match (parts.next(), parts.next()) {
            (Some("user.slice"), Some(slice)) if uid_of(slice).is_some() => {
                Source::Login(uid_of(slice).map(|uid| logins.of(uid)).unwrap_or_default())
            }
            (Some("system.slice"), Some(unit)) => Source::System(unit.to_owned()),
            _ => Source::Other(path.clone()),
        })
    }

    /// Finds what is not known of a job yet: the id Slurm gives most of its processes, and
    /// their owner.
    fn learn(&self, path: &str, job: &mut Job, logins: &mut Logins) -> Result<(), Failure> {
        let own = self.host.processes(path);
        let known = self.pids()?;
        let mut counts: IndexMap<&str, usize> = IndexMap::new();
        for id in own.iter().filter_map(|pid| known.get(pid)) {
            *counts.entry(id).or_default() += 1;
        }
        let most = counts.values().max().copied();
        let first = counts.iter().find(|&(_, &count)| Some(count) == most);
        if let Some((id, _)) = first.filter(|_| job.id.is_empty()) {
            job.id = (*id).to_owned();
        }
        let uids: Vec<u32> = own.iter().filter_map(|pid| self.host.owner(pid)).collect();
        // Root's processes alone (slurmstepd's) say nothing of whose it is.
        let uid = owner(&uids);
        if job.user.is_empty() && uid != 0 {
            job.user = logins.of(uid.into());
        }
        Ok(())
    }
}

/// The uid of a login's slice, "user-1000.slice".
fn uid_of(slice: &str) -> Option<i64> {
    let uid = slice.strip_prefix("user-")?.strip_suffix(".slice")?;
    parse_int(uid).filter(|_| all_digits(uid))
}
