//! The squeue-style selection, applied to every job-based section.

use std::collections::BTreeSet;

use ct_slurm::hosts::hostnames;
use ct_slurm::jobs::array_has;
use ct_slurm::states::code_of;
use ct_text::number::parse_int;
use ct_text::text::{all_digits, glob_matches, listed, partition};

use crate::model::Job;

/// What of the queue a command line asks for. Every list is of globs but the job ids.
#[derive(Debug, Clone, Default)]
pub(crate) struct Filters {
    users: Vec<String>,
    partitions: Vec<String>,
    accounts: Vec<String>,
    qos: Vec<String>,
    names: Vec<String>,
    nodes: Vec<String>,
    jobs: BTreeSet<String>,
    /// Finished jobs too.
    every_state: bool,
    states: BTreeSet<String>,
}

/// The lists as they are typed, "" for one not given.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct Typed<'a> {
    /// The reader, when only their jobs are asked for.
    pub(crate) me: &'a str,
    pub(crate) users: &'a str,
    pub(crate) partitions: &'a str,
    pub(crate) nodes: &'a str,
    pub(crate) states: &'a str,
    pub(crate) jobs: &'a str,
    pub(crate) accounts: &'a str,
    pub(crate) qos: &'a str,
    pub(crate) names: &'a str,
}

fn any<'a>(values: impl IntoIterator<Item = &'a String>, patterns: &[String]) -> bool {
    values
        .into_iter()
        .any(|value| patterns.iter().any(|pattern| glob_matches(value, pattern)))
}

impl Filters {
    pub(crate) fn new(typed: Typed<'_>) -> Self {
        // Split at commas alone, as squeue does: a job name may hold spaces.
        let globs =
            |text: &str| -> Vec<String> { listed(text).into_iter().map(str::to_owned).collect() };
        let states: BTreeSet<String> = listed(typed.states)
            .into_iter()
            .map(str::to_uppercase)
            .collect();
        let me = Some(typed.me.to_owned()).filter(|me| !me.is_empty());
        Filters {
            users: globs(typed.users).into_iter().chain(me).collect(),
            partitions: globs(typed.partitions),
            accounts: globs(typed.accounts),
            qos: globs(typed.qos),
            names: globs(typed.names),
            // Slurm's hostlist syntax, as sinfo and squeue take it; what is left is globs.
            nodes: if typed.nodes.is_empty() {
                Vec::new()
            } else {
                hostnames(typed.nodes)
            },
            jobs: globs(typed.jobs).into_iter().collect(),
            every_state: states.contains("ALL"),
            states: states
                .iter()
                .filter(|state| *state != "ALL")
                .map(|state| code_of(state).to_owned())
                .collect(),
        }
    }

    pub(crate) fn takes_job(&self, job: &Job) -> bool {
        let by_state = if self.states.is_empty() {
            self.every_state || job.active
        } else {
            self.states.contains(&job.state)
        };
        let one = std::slice::from_ref::<String>;
        let tried: Vec<String> = job.qos.split(',').map(str::to_owned).collect();
        let checks = [
            (&self.users, one(&job.user)),
            (&self.partitions, job.partitions.as_slice()),
            (&self.nodes, job.hosts.as_slice()),
            (&self.accounts, one(&job.account)),
            (&self.qos, tried.as_slice()),
            (&self.names, one(&job.name)),
        ];
        by_state
            && checks
                .into_iter()
                .all(|(patterns, values)| patterns.is_empty() || any(values, patterns))
            && (self.jobs.is_empty() || self.jobs.iter().any(|wanted| names_job(wanted, job)))
    }

    /// Whether any job filter was given: the job list then shows what it selects.
    pub(crate) fn narrow(&self) -> bool {
        let lists = [
            &self.users,
            &self.partitions,
            &self.nodes,
            &self.accounts,
            &self.qos,
            &self.names,
        ];
        lists.into_iter().any(|list| !list.is_empty())
            || !self.jobs.is_empty()
            || !self.states.is_empty()
            || self.every_state
    }

    pub(crate) fn by_nodes(&self) -> bool {
        !self.nodes.is_empty()
    }

    pub(crate) fn takes_node(&self, name: &String, partitions: &[String]) -> bool {
        (self.nodes.is_empty() || any([name], &self.nodes))
            && (self.partitions.is_empty() || any(partitions, &self.partitions))
    }

    /// Whether a partition is among those asked for by name.
    pub(crate) fn names_partition(&self, partition: &String) -> bool {
        any([partition], &self.partitions)
    }

    pub(crate) fn takes_partition(&self, partition: &String) -> bool {
        self.partitions.is_empty() || self.names_partition(partition)
    }
}

/// Whether a -j entry names a job: its ID, its label, its array, or (`ARRAY_TASK`) a task still
/// inside its pending array record, as squeue -j finds it.
fn names_job(wanted: &str, job: &Job) -> bool {
    let array = job.array.map(|array| array.to_string()).unwrap_or_default();
    if wanted == job.id.to_string() || wanted == job.label || wanted == array {
        return true;
    }
    let (of, task) = partition(wanted, "_");
    !job.task_spec.is_empty()
        && of == array
        && all_digits(task)
        && parse_int(task).is_some_and(|task| array_has(&job.task_spec, task))
}
