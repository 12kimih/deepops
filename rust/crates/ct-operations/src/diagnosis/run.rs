//! The diagnosis of one node: run in its reservation, a failure confirmed, the node freed and,
//! where it failed twice, drained.

use std::cell::LazyCell;

use ct_slurm::order::SiteOrder;
use ct_slurm::{Error, Kind, Slurm};
use ct_sys::exits::Failure;
use ct_sys::proc::{Call, outcome};
use ct_sys::{output, signals};
use ct_text::text::lines;

use super::NAME;
use super::config::Config;
use super::node::Node;
use super::state::Outcome;
use super::verdict::{Verdict, verdict};

/// The drain reason of a confirmed failure, the failed tests after it: neither NHC nor the
/// maintenance resume lifts it, and it is the only reason this tool writes over.
const REASON: &str = "gpu-diag: ";

#[derive(Debug, Clone)]
pub(super) struct Diagnosis {
    pub(super) result: Outcome,
    pub(super) failed: Vec<String>,
    pub(super) why: String,
    pub(super) drained: bool,
    /// The last output as dcgmi wrote it.
    pub(super) raw: String,
}

/// One run: `dcgmi diag` as a Slurm job inside the reservation that holds every GPU of the node,
/// so accounting and sq show them used and the job's cgroup gives the devices.
fn run(node: &Node, reservation: &str, config: &Config) -> (Verdict, String) {
    let mut argv = vec![
        "srun".to_owned(),
        format!("--reservation={reservation}"),
        format!("--nodelist={}", node.name),
        "--nodes=1".to_owned(),
        "--ntasks=1".to_owned(),
        "--exclusive".to_owned(),
        format!("--gres={}", node.gres),
        format!("--time={}", config.run_minutes()),
        "--job-name=gpu-diag".to_owned(),
        "--quiet".to_owned(),
        config.program.clone(),
    ];
    if config.program == "dcgmi" {
        argv.push("diag".to_owned());
    }
    if !config.hostengine.is_empty() {
        argv.extend(["--host".to_owned(), config.hostengine.clone()]);
    }
    argv.extend(["-r".to_owned(), config.level.to_string(), "-j".to_owned()]);
    let done = outcome(Call::new(argv, config.patience()));
    let mut found = verdict(done.status, &done.stdout);
    if let Verdict::Error(why) = &mut found
        && let Some(last) = lines(&done.stderr).last()
    {
        *why = format!("{why}: {last}");
    }
    (found, done.stdout)
}

/// Diagnoses a node, empty and held by the reservation. Every Slurm call that fails is the
/// tool's error, never the node's.
pub(super) fn diagnose(
    node: &Node,
    reservation: &str,
    config: &Config,
    slurm: &Slurm,
) -> Result<Diagnosis, Failure> {
    let (first, raw) = run(node, reservation, config);
    let mut done = Diagnosis {
        result: Outcome::Pass,
        failed: Vec::new(),
        why: String::new(),
        drained: false,
        raw,
    };
    match first {
        Verdict::Pass => {}
        Verdict::Error(why) => {
            done.result = Outcome::Error;
            done.why = why;
        }
        Verdict::Fail(failed) => confirm(&mut done, failed, run(node, reservation, config)),
    }
    // Ctrl-C ended a run, not the hold: the node is freed first.
    let stopped = signals::take();
    release(reservation, slurm);
    stopped.map_or_else(signals::check, Err)?;
    if done.result == Outcome::Fail && config.drain_on_failure {
        match drain(node, &done.failed, slurm) {
            Ok(None) => done.drained = true,
            Ok(Some(why)) => done.why = why,
            Err(error) => done.why = format!("not drained: {error}"),
        }
        signals::check()?;
    }
    Ok(done)
}

/// What a failure is after its second run.
fn confirm(done: &mut Diagnosis, failed: Vec<String>, again: (Verdict, String)) {
    let (again, raw) = again;
    done.raw = raw;
    match again {
        Verdict::Fail(failed) => {
            done.result = Outcome::Fail;
            done.failed = failed;
        }
        Verdict::Pass => {
            done.result = Outcome::Flaky;
            done.failed = failed;
        }
        Verdict::Error(why) => {
            done.result = Outcome::Error;
            done.why = format!(
                "failed ({}), then the rerun could not run: {why}",
                failed.join(", ")
            );
            done.failed = failed;
        }
    }
}

/// Deletes a reservation, so its node takes jobs again. One that Slurm keeps ends by itself at its
/// Duration, and is no longer waited for.
pub(super) fn release(reservation: &str, slurm: &Slurm) {
    let name = format!("ReservationName={reservation}");
    if let Err(error) = slurm.run(&["scontrol", "delete", &name])
        && signals::check().is_ok()
    {
        output::say(&format!(
            "{NAME}: {reservation} stays until it ends: {error}"
        ));
    }
}

/// Drains a node for its failed tests; why not, where it has another reason by now. The node is
/// read again first: a drain over a reason someone else set would write over it, and the node is
/// out of service already: the owner of that reason decides.
fn drain(node: &Node, failed: &[String], slurm: &Slurm) -> Result<Option<String>, Error> {
    let fresh = slurm.load_some(Kind::Nodes, &[&node.name])?;
    let order: LazyCell<SiteOrder> = LazyCell::new(SiteOrder::load);
    let records = fresh.records().iter();
    let records = records.map(|record| Node::of(record, &order));
    let Some(fresh) = records.into_iter().find(|fresh| fresh.name == node.name) else {
        return Ok(Some(
            "not drained: Slurm no longer knows the node".to_owned(),
        ));
    };
    if !fresh.reason.is_empty() && !fresh.reason.starts_with(REASON) {
        return Ok(Some(format!(
            "not drained: it has another reason now ({})",
            fresh.reason
        )));
    }
    let (name, reason) = (
        format!("nodename={}", node.name),
        format!("reason={REASON}{}", failed.join(",")),
    );
    slurm.run(&["scontrol", "update", &name, "state=drain", &reason])?;
    Ok(None)
}
