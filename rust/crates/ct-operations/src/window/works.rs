//! The works a window carries. Each says what it needs stopped, what it would tell people, whether
//! it is done, and what would refuse it now; and carries itself, asking the window right before
//! each step that takes something.

mod hand;
mod moving;
pub(super) mod private;

use ct_sys::exits::Failure;
use ct_text::Json;

use super::config;
use super::jobs::{Job, Need};
use super::run::{Leave, Run};
use super::stop::Stop;
use hand::Hand;
use moving::Moving;
use private::{Private, Settings};

/// The kinds, as a config names them.
pub(super) const KINDS: [&str; 3] = [moving::KIND, private::KIND, hand::KIND];

pub(super) enum Work {
    Moving(Moving),
    Private(Private),
    Hand(Hand),
}

/// What a person is told of a work before the window.
pub(super) struct Told {
    pub(super) user: String,
    pub(super) text: String,
    /// The jobs it speaks of: the window's own notice of a cancel leaves them out.
    pub(super) jobs: Vec<String>,
}

impl Work {
    /// The work a config states, or what is wrong with it.
    pub(super) fn read(work: &Json) -> Result<Self, String> {
        let kind = work.get("kind").text();
        let read = |settings| match kind {
            moving::KIND => Some(Moving::read(settings).map(Work::Moving)),
            private::KIND => Some(Private::read(settings).map(Work::Private)),
            hand::KIND => Some(Hand::read(settings).map(Work::Hand)),
            _ => None,
        };
        let Some(read) = work.as_map().and_then(read) else {
            let kinds = config::kinds();
            return Err(format!("a work is one of {kinds}, not {}", work.repr()));
        };
        read.map_err(|why| format!("work {kind}: {why}"))
    }

    /// Its name in the state, the metrics and the go-ahead.
    pub(super) fn label(&self) -> String {
        match self {
            Work::Moving(work) => format!("{} {}", moving::KIND, work.source),
            Work::Private(_) => private::KIND.to_owned(),
            Work::Hand(work) => format!("{} {}", hand::KIND, work.what),
        }
    }

    /// The jobs it needs gone.
    pub(super) fn jobs(&self) -> Need {
        match self {
            Work::Moving(work) => Need::Under(vec![work.source.clone()]),
            Work::Private(_) => Need::none(),
            Work::Hand(_) => Need::All,
        }
    }

    /// The logins that keep their sessions where it needs the others' ended.
    pub(super) fn keeps(&self) -> Option<&[String]> {
        match self {
            Work::Private(work) => Some(&work.excluded),
            Work::Moving(_) | Work::Hand(_) => None,
        }
    }

    /// Every place it takes from or writes in, but the settings file of `pam_namespace`.
    pub(super) fn places(&self) -> Vec<String> {
        let places = match self {
            Work::Moving(work) => vec![work.source.clone(), work.home_root.clone()],
            Work::Private(work) => [work.paths.as_slice(), &work.nested].concat(),
            Work::Hand(_) => Vec::new(),
        };
        places
            .into_iter()
            .filter(|place| !place.is_empty())
            .collect()
    }

    /// The settings of `pam_namespace` it writes.
    pub(super) fn settings(&self) -> Option<&Settings> {
        match self {
            Work::Private(work) => Some(&work.settings),
            Work::Moving(_) | Work::Hand(_) => None,
        }
    }

    /// What the administrators do themselves, where it is theirs.
    pub(super) fn by_hand(&self) -> Option<&str> {
        match self {
            Work::Hand(work) => Some(&work.what),
            Work::Moving(_) | Work::Private(_) => None,
        }
    }

    pub(super) fn tells(&self, run: &Run<'_>, jobs: &[Job]) -> Vec<Told> {
        match self {
            Work::Moving(work) => work.tells(run, jobs),
            Work::Private(_) | Work::Hand(_) => Vec::new(),
        }
    }

    /// Whether the system shows it done.
    pub(super) fn is_done(&self, run: &Run<'_>) -> bool {
        match self {
            Work::Moving(work) => work.is_done(),
            Work::Private(work) => work.is_done() && !run.has_begun(private::KIND),
            Work::Hand(_) => run.state.has_ended(&self.label()),
        }
    }

    pub(super) fn refusals(&self) -> Vec<String> {
        match self {
            Work::Moving(work) => work.refusals(),
            Work::Private(work) => work.refusals(),
            Work::Hand(_) => Vec::new(),
        }
    }

    /// Takes back what a run of it that was cut off left on.
    pub(super) fn finish(&self, run: &mut Run<'_>) -> Result<(), Failure> {
        match self {
            Work::Private(work) => work.finish(run, &self.label()),
            Work::Moving(_) | Work::Hand(_) => Ok(()),
        }
    }

    /// Carries it, with the window's leave to begin; each step that takes something asks again.
    pub(super) fn carry(&self, run: &mut Run<'_>, _: &Leave) -> Result<(), Stop> {
        let label = self.label();
        match self {
            Work::Moving(work) => work.carry(run, &label),
            Work::Private(work) => work.carry(run, &label),
            Work::Hand(_) => Hand::carry(run, &label),
        }
    }
}
