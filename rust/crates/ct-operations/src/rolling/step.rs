//! One step of the round: the node in progress looked at, then the next one asked for.

use ct_slurm::Slurm;
use ct_sys::exits::Failure;
use ct_sys::signals;
use ct_text::number::float;
use indexmap::IndexMap;

use super::cluster::{self, Jobs, NOT_SLURMS, Node, unarmed};
use super::config::Config;
use super::facts::{self, Verdict};
use super::round::{Round, Taken};
use crate::diagnosis::update::{Diagnoses, Said};

/// Seconds a node is held for its diagnosis past the end of its jobs and its reboot: a step comes
/// each hour.
const HELD_MARGIN: f64 = 3.0 * 3600.0;
/// Seconds a job without an end is waited for at most.
const HELD_NO_END: f64 = 30.0 * 86400.0;

/// What a step did.
#[derive(Debug, Default)]
pub(super) struct Done {
    pub(super) said: Vec<String>,
    /// Why no node may be asked for.
    pub(super) refused: Vec<String>,
}

pub(super) struct Step<'a> {
    pub(super) config: &'a Config,
    pub(super) slurm: &'a Slurm,
    pub(super) diagnoses: Option<&'a Diagnoses>,
    pub(super) now: f64,
}

/// What became of the node in progress.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Progress {
    /// None is, any more or yet.
    Free,
    /// It is not back yet, or stopped the round.
    Stay,
}

impl Step<'_> {
    /// Moves the round on. What the step is about to do is saved before it does it: slurmctld may
    /// take a request whose answer never came, and that node is then found in progress, not out of
    /// service with another asked for beside it.
    pub(super) fn go(&self, round: &mut Round) -> Result<Done, Failure> {
        let mut done = Done::default();
        if round.name().is_empty() || round.has_failed() {
            return Ok(done);
        }
        let mut nodes = cluster::nodes(self.slurm)?;
        if let Some(asking) = round.take_asking() {
            nodes = self.recover(round, asking, nodes, &mut done.said)?;
        }
        if self.look_after(round, &nodes, &mut done.said)? == Progress::Free
            && !round.pending().is_empty()
        {
            self.pick(round, &nodes, &mut done)?;
        }
        Ok(done)
    }

    /// What became of a request whose answer the state does not know: in progress, or not taken,
    /// and then its node is freed of the hold for its diagnosis.
    fn recover(
        &self,
        round: &mut Round,
        asking: Taken,
        nodes: IndexMap<String, Node>,
        said: &mut Vec<String>,
    ) -> Result<IndexMap<String, Node>, Failure> {
        let name = asking.node().to_owned();
        let taken = nodes.get(&name).is_some_and(|node| {
            node.is_rebooting()
                || node.reason.starts_with(&self.config.reason)
                || node.booted_after(asking.issued())
        });
        if taken {
            said.push(format!(
                "{name}: asked to reboot, though the answer never came"
            ));
            round.begin(asking);
            return Ok(nodes);
        }
        said.push(format!("{name}: its reboot was not taken"));
        if !asking.is_held() {
            return Ok(nodes);
        }
        self.free(&name)?;
        // Without its hold.
        Ok(cluster::nodes(self.slurm)?)
    }

    fn free(&self, node: &str) -> Result<(), Failure> {
        if let Some(diagnoses) = self.diagnoses {
            diagnoses.free(node, self.slurm);
        }
        signals::check()
    }

    /// The node in progress: back and diagnosed, still going, or failed, which stops the round.
    fn look_after(
        &self,
        round: &mut Round,
        nodes: &IndexMap<String, Node>,
        said: &mut Vec<String>,
    ) -> Result<Progress, Failure> {
        let Some(current) = round.current() else {
            return Ok(Progress::Free);
        };
        let name = current.node();
        let unknown = Node::unknown();
        let node = nodes.get(name).unwrap_or(&unknown);
        let booted = node.booted_after(current.issued());
        if let Some(wrong) = node.gone_wrong(booted, &self.config.reason) {
            round.fail(name, &wrong);
            if current.is_held() {
                self.free(name)?;
            }
            said.push(format!(
                "{name}: did not come back ({wrong}): the round stops"
            ));
            return Ok(Progress::Stay);
        }
        if !booted || !node.is_back() {
            if !booted {
                self.clear(name, said)?;
            }
            return Ok(Progress::Stay);
        }
        if current.is_held() {
            let found = match self.diagnoses {
                Some(diagnoses) => diagnoses.diagnose(name, self.slurm)?,
                // The component went while the node was in the round.
                None => Said::error("no diagnosis is deployed here"),
            };
            let detail: Vec<String> = [found.failed.join(","), found.why.clone()]
                .into_iter()
                .filter(|part| !part.is_empty())
                .collect();
            let detail = detail.join(", ");
            let result = found.result;
            said.push(if detail.is_empty() {
                format!("{name}: GPU diagnosis: {result}")
            } else {
                format!("{name}: GPU diagnosis: {result} ({detail})")
            });
            if found.failed() {
                round.fail(name, &format!("its GPUs failed their diagnosis ({detail})"));
                return Ok(Progress::Stay);
            }
        }
        round.finish(name);
        said.push(format!("{name}: updated and back"));
        // Or what fails after this would have the node diagnosed again.
        round.save(&self.config.state)?;
        Ok(Progress::Free)
    }

    /// Asks for the next node: of those in service with something to update, the one whose jobs
    /// end soonest. Without one the round ends.
    fn pick(
        &self,
        round: &mut Round,
        nodes: &IndexMap<String, Node>,
        done: &mut Done,
    ) -> Result<(), Failure> {
        done.refused = unarmed(self.slurm, self.config)?;
        if !done.refused.is_empty() {
            let refused = done.refused.iter();
            done.said
                .extend(refused.map(|why| format!("no node asked to reboot: {why}")));
            return Ok(());
        }
        let known = facts::read(&self.config.prometheus);
        signals::check()?;
        let (mut out, mut level, mut take) = (Vec::new(), Vec::new(), Vec::new());
        for name in round.pending() {
            let why = match nodes.get(&name) {
                None => Some(NOT_SLURMS.to_owned()),
                Some(node) => node.out_of_service(),
            };
            if let Some(why) = why {
                out.push((name, why));
                continue;
            }
            match known.judge(&name, self.now) {
                Verdict::Updates(why) => take.push((name, why)),
                Verdict::Level(why) => level.push((name, why)),
            }
        }
        if take.is_empty() {
            round.end(&out, &level);
            let out = out.iter();
            done.said
                .extend(out.map(|(name, why)| format!("{name}: skipped, out of service ({why})")));
            let level = level.iter();
            done.said
                .extend(level.map(|(name, why)| format!("{name}: up to date ({why})")));
            return Ok(());
        }
        let ends = Jobs::read(self.slurm, &self.config.requeue)?.ends;
        // An idle node first, one with a job without an end last, the round's order between equals.
        let end = |name: &str| Until::of(name, &ends);
        let Some((name, why)) = take.into_iter().min_by_key(|(name, _)| end(name)) else {
            return Ok(());
        };
        let until = end(&name);
        // Written before the hold is made: one left by a step cut short here is found and freed.
        round
            .asking(&Taken::new(&name, self.now, &why, true))
            .save(&self.config.state)?;
        let held = self.hold(&name, until, &mut done.said)?;
        cluster::reboot(
            self.slurm,
            &name,
            &format!("{} {}", self.config.reason, round.name()),
        )?;
        round.begin(Taken::new(&name, self.now, &why, held));
        done.said.push(format!(
            "{name}: asked to reboot when empty ({why}; {})",
            until.words(self.now)
        ));
        self.clear(&name, &mut done.said)?;
        let out = out
            .into_iter()
            .map(|(name, why)| (name, format!("out of service ({why})")));
        let passed: Vec<(String, String)> = out.chain(level).collect();
        round.pass_over(&passed);
        let passed = passed.iter();
        done.said
            .extend(passed.map(|(name, why)| format!("{name}: passed over for now, {why}")));
        Ok(())
    }

    /// Sends back to the queue what the round does not wait for on a node (`cluster::clear`).
    fn clear(&self, name: &str, said: &mut Vec<String>) -> Result<(), Failure> {
        said.extend(cluster::clear(self.slurm, name, &self.config.requeue)?);
        signals::check()
    }

    /// Holds a node, from now to its diagnosis; whether it is held.
    fn hold(&self, name: &str, until: Until, said: &mut Vec<String>) -> Result<bool, Failure> {
        let Some(diagnoses) = self.diagnoses else {
            return Ok(false);
        };
        let wait = match until {
            Until::Empty => 0.0,
            Until::At(end) => (float(end) - self.now).max(0.0),
            Until::Endless => HELD_NO_END,
        };
        let seconds = wait + float(self.config.resume_timeout) + HELD_MARGIN;
        let held = diagnoses.hold(name, seconds, self.slurm);
        signals::check()?;
        Ok(held.unwrap_or_else(|error| {
            said.push(format!("{name}: not held for its GPU diagnosis: {error}"));
            false
        }))
    }
}

/// When a node's last job ends.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Until {
    /// It has none.
    Empty,
    At(i64),
    /// One of them has no end.
    Endless,
}

impl Until {
    fn of(node: &str, ends: &IndexMap<String, Option<i64>>) -> Self {
        match ends.get(node) {
            None | Some(Some(0)) => Until::Empty,
            Some(Some(end)) => Until::At(*end),
            Some(None) => Until::Endless,
        }
    }

    fn words(self, now: f64) -> String {
        match self {
            Until::Empty => "no job on it".to_owned(),
            Until::Endless => "a job on it has no end".to_owned(),
            Until::At(end) => {
                let hours = (float(end) - now).max(0.0) / 3600.0;
                format!("its jobs end within {hours:.0} h")
            }
        }
    }
}
