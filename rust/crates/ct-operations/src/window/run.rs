//! One look at a window: what it knows, and whether it may take anything now.

use std::cell::LazyCell;
use std::collections::BTreeSet;

use ct_notify::cards::{Said, Severity};
use ct_notify::slack::Slack;
use ct_slurm::Slurm;
use ct_slurm::order::SiteOrder;
use ct_sys::exits::Failure;
use ct_sys::output;
use ct_text::Json;
use ct_text::json::object;

use super::config::Config;
use super::jobs::Need;
use super::metrics;
use super::moment::Moment;
use super::state::{Edge, Key, Phase, State};
use super::stop::Stop;
use super::works::Work;

/// The window's leave to take one thing now, from [`Run::take`] alone and for one step alone:
/// whatever takes something wants to see it, so a new step cannot forget to ask.
#[derive(Debug)]
pub(super) struct Leave(());

pub(super) struct Run<'a> {
    pub(super) config: &'a Config,
    pub(super) state: State,
    /// Its start; the start of time where no window is set.
    pub(super) start: Moment,
    pub(super) slurm: Slurm,
    /// Read where a job is placed, and not before: a facts file that is broken is complained of
    /// there alone.
    pub(super) order: LazyCell<SiteOrder>,
    /// None where nobody can be told anything: a window never fails for it.
    pub(super) slack: Option<Slack>,
    /// Why its token could not be read, until that is said.
    pub(super) mute: Option<String>,
}

impl<'a> Run<'a> {
    /// The window with its state. One whose state is damaged or cannot be read does nothing and
    /// stands still at every look, which the administrators are told.
    pub(super) fn new(config: &'a Config) -> Result<Self, Failure> {
        let (slack, mute) = match super::people::client(config) {
            Ok(slack) => (slack, None),
            Err(why) => (None, Some(why)),
        };
        let mut run = Run {
            config,
            state: State::blank(),
            start: Moment::of(&config.start),
            slurm: Slurm::from_env(),
            order: LazyCell::new(SiteOrder::load),
            slack,
            mute,
        };
        match State::load(config) {
            Ok(state) => run.state = state,
            Err(why) => {
                run.call(
                    Severity::Critical,
                    "Maintenance cannot read its own record",
                    &Said {
                        effect: "Nothing is stopped, done or opened until it can: one under way \
                                 keeps the cluster closed until its reservation ends, and one to \
                                 come does not start.",
                        now: &format!("{why}."),
                        todo: "Put the file right. Moved away, the maintenance begins anew at the \
                               next look.",
                        ..Said::default()
                    },
                )?;
                return Err(Failure::CannotRun(why));
            }
        }
        Ok(run)
    }

    pub(super) fn is_set(&self) -> bool {
        !self.config.start.is_empty()
    }

    /// The end the config states.
    pub(super) fn stated_end(&self) -> Moment {
        Moment::of(&self.config.end)
    }

    /// The end that holds.
    pub(super) fn end(&self) -> Moment {
        Moment::of(self.state.end())
    }

    // What the works need stopped.

    /// What the works need stopped of the jobs, together.
    pub(super) fn need(&self) -> Need {
        let works = self.config.works.iter();
        works.map(Work::jobs).fold(Need::none(), Need::and)
    }

    /// What a window still to be carried needs stopped. One that ended needs nothing: the cluster
    /// opened, and the role, which reserves the nodes for what this says, would close it again at
    /// any later deploy.
    pub(super) fn outstanding(&self) -> Json {
        if self.state.is_over() {
            return object([("jobs", Need::none().json()), ("sessions", Json::Null)]);
        }
        // The logins that every work which ends sessions leaves alone.
        let keeps = self.config.works.iter().filter_map(Work::keeps);
        let kept = keeps
            .map(|logins| {
                logins
                    .iter()
                    .map(String::as_str)
                    .collect::<BTreeSet<&str>>()
            })
            .reduce(|one, other| one.intersection(&other).copied().collect());
        let kept = kept.map(|logins| logins.into_iter().collect::<Vec<&str>>());
        object([
            ("jobs", self.need().json()),
            ("sessions", kept.map_or(Json::Null, Json::from)),
        ])
    }

    // The state, and what is said of it.

    pub(super) fn save(&self) -> Result<(), Failure> {
        self.state.save(self.config)
    }

    pub(super) fn enter(&mut self, phase: Phase, why: &str) -> Result<(), Failure> {
        self.state.set(Key::Phase, phase.word());
        self.state.set(Key::Why, why);
        self.state.set(Key::At, Moment::now().0);
        self.save()?;
        metrics::write(self)
    }

    /// A line for the journal.
    #[expect(clippy::unused_self, reason = "what a window says, said by it")]
    pub(super) fn log(&self, text: &str) -> Result<(), Failure> {
        output::write(&format!("{} {text}\n", Moment::now().minute()))
    }

    /// Something the run did, kept with the state.
    pub(super) fn step(&mut self, text: &str) -> Result<(), Failure> {
        self.log(text)?;
        let step = vec![Moment::now().minute(), text.to_owned()];
        self.state.push(Key::Steps, step);
        self.save()
    }

    /// Something an administrator should read that does not stop the window. It is kept with the
    /// state: the look that ends the window may be another one.
    pub(super) fn note(&mut self, text: &str) -> Result<(), Failure> {
        self.log(&format!("note: {text}"))?;
        self.state.note(text);
        Ok(())
    }

    /// One edge of a work that must be seen to end.
    pub(super) fn mark(&mut self, work: &str, edge: Edge) -> Result<(), Stop> {
        let now = Moment::now().0;
        self.state.change(Key::Marks, |marks| {
            let mut mark = marks
                .get(work)
                .and_then(Json::as_map)
                .cloned()
                .unwrap_or_default();
            mark.insert(edge.word(), now.into());
            marks.insert(work, Json::Map(mark));
        });
        Ok(self.step(&format!("{work}: {}", edge.word()))?)
    }

    /// A work changes things from here on; until it ended it is not done, whatever the system
    /// shows. Kept from one window to the next.
    pub(super) fn began(&mut self, work: &str) -> Result<(), Failure> {
        let now = Moment::now().0;
        self.state
            .change(Key::Work, |begun| begun.insert(work, now.into()));
        self.save()
    }

    pub(super) fn ended(&mut self, work: &str) -> Result<(), Failure> {
        self.state.change(Key::Work, |begun| begun.remove(work));
        self.save()
    }

    pub(super) fn has_begun(&self, work: &str) -> bool {
        self.state.get(Key::Work).find(work).is_some()
    }

    // The go-ahead.

    /// What a go-ahead is given for: the start, the end and the works, by their labels, not by the
    /// settings the roles derive, such as the logins a move knows.
    pub(super) fn window(&self) -> Json {
        let works = self.config.works.iter().map(|work| work.label().into());
        Json::List(vec![
            self.config.start.as_str().into(),
            self.config.end.as_str().into(),
            Json::List(works.collect()),
        ])
    }

    pub(super) fn is_confirmed(&self) -> bool {
        self.state.go_ahead() == self.window().items()
    }

    /// Whether the window is one to act on that nobody gave a go-ahead for as it is set now; on
    /// report nothing is taken, so none is asked for.
    pub(super) fn lacks_go_ahead(&self) -> bool {
        self.config.acts() && !self.is_confirmed()
    }

    /// Why this window may take nothing now, None when it may. The one answer for every step that
    /// takes ([`Run::take`]), read from the clock, the config and the go-ahead on record, never
    /// from how far the state file says the window came. A rehearsal takes only what was made for
    /// it, so nothing that is taken by a program of the host: the live scontrol, scancel or
    /// loginctl knows no rehearsal.
    pub(super) fn may_not_take(&self, by: Option<&str>) -> Option<String> {
        let (config, now) = (self.config, Moment::now());
        if config.rehearsal {
            return by.map(|by| format!("it is a rehearsal, and {by} is the live cluster's"));
        }
        if !self.is_set() {
            Some("no window is set".to_owned())
        } else if self.state.is_over() {
            Some(format!("it is over ({})", self.state.phase()))
        } else if !config.acts() {
            Some(format!("it is on {}", config.mode))
        } else if now < self.start {
            Some(format!("it starts at {}", config.start))
        } else if now >= self.end() {
            Some(format!("it ended at {}", self.state.end()))
        } else if !self.is_confirmed() {
            let command = &config.command;
            Some(format!(
                "it is not confirmed as it is set now (`{command} confirm`)"
            ))
        } else {
            None
        }
    }

    /// Refuses unless the window may do this now, by a program of the host where one does it. Each
    /// function that takes something calls it right before it does, so that no step rests on what
    /// an earlier one looked at.
    pub(super) fn take(&self, what: &str, by: Option<&str>) -> Result<Leave, Stop> {
        self.config.mode.require(what)?;
        match self.may_not_take(by) {
            None => Ok(Leave(())),
            Some(why) => Err(Stop::Refused(format!(
                "the window {} may not {what}: {why}",
                self.config.start
            ))),
        }
    }
}
