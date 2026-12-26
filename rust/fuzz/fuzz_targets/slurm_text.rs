//! Slurm's words: no text of them ends the program, and a host list made of names reads as them.
#![no_main]

use std::collections::BTreeSet;

use ct_slurm::tres::Tres;
use ct_slurm::{cgroup, gres, gres_conf, hosts, jobs, sizes, states};
use libfuzzer_sys::{Corpus, fuzz_target};

const SIZES: [&str; 6] = ["systemd", "docker", "prometheus", "slurm", "storage", "xfs"];

/// Whether a list in it is longer than any cluster's: each is made whole, as in the Python.
fn is_wide(text: &str) -> bool {
    let mut numbers = text.split(|c: char| !c.is_numeric());
    numbers.any(|number| number.chars().count() > 4) || text.matches('[').count() > 3
}

fn is_name(name: &str) -> bool {
    name.is_ascii() && !name.contains(['[', ']', ',', '(', '\n']) && !name.starts_with("None")
}

/// What makes no list of what it reads, and so takes numbers of any length.
fn counted(text: &str) {
    for name in SIZES {
        let _ = sizes::form(name).map(|form| form.parse(text));
    }
    let _ = (sizes::memory_mib(text), jobs::array_tasks(text));
    let _ = jobs::array_has(text, 3);
    let _ = jobs::partition_defaults(text);
    let tres = Tres::parse(text);
    for key in tres.keys() {
        let _ = (tres.get(key), tres.count(key));
    }
    let _ = (tres.typed("gpu"), cgroup::classify(text));
    let _ = (cgroup::job_path(text), states::node_reason(text));
    let _ = (states::reason_family(text), states::rank(text));
    let _ = states::code_of(text);
    let _ = (gres::items(text), gres::node_gpus(text));
    let names: Vec<String> = text.split(',').map(str::to_owned).collect();
    let _ = hosts::hostlist(&names, str::to_owned);
}

fuzz_target!(|text: &str| -> Corpus {
    counted(text);
    if is_wide(text) {
        return Corpus::Keep;
    }
    let _ = (gres::slots(text, "gpu"), gres::indexes(text, "gpu"));
    let _ = (gres_conf::node_lines(text, "n1"), gres_conf::files(text));
    let _ = gres_conf::autodetect_type(text, &["h100", "a100"]);
    let _ = (gres_conf::nvml_name(text), hosts::expand_ranges(text));

    let names = hosts::hostnames(text);
    if names.iter().all(|name| is_name(name)) {
        let short = hosts::hostlist(&names, str::to_owned);
        let again = hosts::hostnames(&short);
        let set = |names: &[String]| names.iter().cloned().collect::<BTreeSet<_>>();
        assert_eq!(set(&again), set(&names), "{short}");
    }

    let _ = jobs::array_task_ids(text);
    Corpus::Keep
});
