//! A reply of any shape is refused or read: nothing a record holds ends the program.
#![no_main]

use std::slice;

use ct_slurm::states::{JobState, NodeState};
use ct_slurm::{Kind, gres, jobs, placing, read, tres};
use ct_text::json;
use libfuzzer_sys::{Corpus, fuzz_target};

const KINDS: [Kind; 11] = [
    Kind::Nodes,
    Kind::Partitions,
    Kind::Jobs,
    Kind::JobsDetail,
    Kind::Reservations,
    Kind::Qos,
    Kind::Config,
    Kind::Associations,
    Kind::Accounting,
    Kind::Usage,
    Kind::Clusters,
];

/// Whether a list in it is longer than any cluster's: each is made whole, as in the Python.
fn is_wide(text: &str) -> bool {
    let mut numbers = text.split(|c: char| !c.is_numeric());
    numbers.any(|number| number.chars().count() > 4) || text.matches('[').count() > 8
}

fuzz_target!(|given: (u8, &str)| -> Corpus {
    let (kind, text) = given;
    let _ = read::parse(KINDS[usize::from(kind) % KINDS.len()], text, "");
    let Ok(value) = json::parse(text) else {
        return Corpus::Keep;
    };
    // Every record by itself too: a whole reply is seldom hit upon.
    let records = match value.items() {
        [] => slice::from_ref(&value),
        items => items,
    };
    for job in records {
        let _ = (jobs::accounting_label(job), jobs::waiting(job));
        let _ = (
            placing::unrunnable(job, records),
            read::num(job),
            read::seconds(job),
        );
        let _ = (JobState::of(job).code(), NodeState::of(job).full());
        let _ = (tres::listed(job), tres::step_usage(job, tres::Stat::Max));
        if is_wide(text) {
            continue;
        }
        let _ = (jobs::label(job), jobs::tasks(job), jobs::node_cpus(job));
        let _ = (jobs::cpus_per_gpu(job), jobs::cores_kept(job));
        let _ = jobs::expected_cpus(job, 2, jobs::Select::of(None));
        let _ = gres::of_job(job);
    }
    let _ = jobs::job_ends(records);
    Corpus::Keep
});
