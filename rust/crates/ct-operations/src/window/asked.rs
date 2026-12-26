//! What an administrator asks of a window: their go-ahead, the works, an extension, and that it ends.

use ct_notify::cards::{Said, Severity};
use ct_sys::exits::Failure;
use ct_sys::output;
use ct_text::Json;

use super::life::Rest;
use super::metrics;
use super::moment::Moment;
use super::run::Run;
use super::state::{Key, Phase};
use super::stop::Stop;
use super::text;

impl Run<'_> {
    /// Their go-ahead for this window, kept with its state until the window changes. One under way
    /// that changed takes it again, and its new end with it.
    pub(super) fn confirm(&mut self, who: &str) -> Result<(), Stop> {
        let refused = |why: String| Err(Stop::Refused(why));
        if !self.is_set() {
            return refused("no window is set: nothing to confirm".to_owned());
        }
        let under_way = self.state.is_under_way();
        if self.state.is_over() || (under_way && self.is_confirmed()) {
            let phase = self.state.phase();
            return refused(format!(
                "the window is {phase}: its start has run, nothing to confirm"
            ));
        }
        let end = if under_way {
            self.state.end()
        } else {
            &self.config.end
        };
        let now = Moment::now();
        if now >= Moment::of(end) || now >= self.stated_end() {
            return refused(format!("the window ended at {end}: nothing to confirm"));
        }
        let ended_at = self.state.go_ahead().get(1).cloned();
        let window = self.window();
        self.state.confirm(window, who, now);
        self.step(&format!("confirmed by {who}"))?;
        if under_way && ended_at != Some(Json::from(self.config.end.as_str())) {
            self.extend(self.stated_end())?;
        }
        Ok(metrics::write(self)?)
    }

    /// What `works` takes, a line each, for the person who runs it.
    fn told_first(&self) -> Result<Vec<String>, Failure> {
        if self.only_finishes() {
            return Ok(vec![
                "the works began before: none is carried again, the window finishes and opens"
                    .to_owned(),
            ]);
        }
        let (mut out, need) = (Vec::new(), self.need());
        if !self.state.flag(Key::Prepared) && !self.config.rehearsal && !need.is_none() {
            let jobs = self.unstopped(&need)?;
            let jobs = jobs.unwrap_or_else(|| "no job".to_owned());
            out.push(format!("cancels: {jobs}"));
        }
        for work in &self.config.works {
            let met = if work.is_done(self) {
                "done already".to_owned()
            } else {
                let met = self.meets(work)?.join("; ");
                Some(met)
                    .filter(|met| !met.is_empty())
                    .unwrap_or_else(|| "ready".to_owned())
            };
            out.push(format!("carries {}: {met}", work.label()));
        }
        Ok(out)
    }

    /// The works, by an administrator: what they take, said, then they. The go-ahead on record is
    /// all this asks for, and nothing stands in for it.
    pub(super) fn works(&mut self) -> Result<u8, Failure> {
        for line in self.told_first()? {
            output::write(&format!("{line}\n"))?;
        }
        let takes = self.config.acts() && !self.only_finishes();
        if let Some(why) = self.may_not_take(None)
            && (self.state.is_over() || takes)
        {
            let start = &self.config.start;
            return Err(Failure::CannotRun(format!(
                "nothing done: the window {start}: {why}"
            )));
        }
        let status = self.works_now(Rest::AsItStands)?;
        metrics::write(self)?;
        Ok(status)
    }

    /// An extension of a window under way: its end so many minutes past the end, said in the status
    /// channel.
    pub(super) fn extend_by(&mut self, minutes: f64) -> Result<(), Stop> {
        if !self.state.is(Phase::Waiting) && !self.state.is(Phase::Running) {
            return Err(Stop::Refused(format!(
                "the window is {}: only one under way is extended",
                self.state.phase()
            )));
        }
        let until = self.end().plus(minutes * 60.0);
        if !self.extend(until)? {
            let why = self.state.notes().last().copied().unwrap_or_default();
            return Err(Stop::Refused(format!(
                "not extended, it still ends {}: {why}",
                self.state.end()
            )));
        }
        self.say(&text::extended(&self.config.title, until))?;
        Ok(metrics::write(self)?)
    }

    /// A person's word that the window ends as it stands, before its start or under way: the
    /// cluster open, nothing more stopped or done. No proof of logins holds it back.
    pub(super) fn called_off(&mut self, who: &str) -> Result<(), Stop> {
        if !self.is_set() {
            return Err(Stop::Refused(
                "no window is set: nothing to call off".to_owned(),
            ));
        }
        if self.state.is_over() {
            let phase = self.state.phase();
            return Err(Stop::Refused(format!(
                "the window is over ({phase}): nothing to call off"
            )));
        }
        self.open()?;
        self.take_back()?;
        let begun = self.state.is_under_way();
        let title = &self.config.title;
        let line = if begun {
            text::ended(title, Moment::now())
        } else {
            text::called_off(title)
        };
        self.say(&line)?;
        self.step(&format!("called off by {who}"))?;
        self.call(
            Severity::Info,
            &format!("Maintenance called off by {who}"),
            &Said {
                effect: "The cluster is open.",
                now: &self.with_notes(Some(self.stands())),
                todo: "If it is still needed, set a new one in the schedule and tell people.",
                ..Said::default()
            },
        )?;
        let phase = if begun {
            Phase::Skipped
        } else {
            Phase::Unconfirmed
        };
        Ok(self.enter(phase, &format!("called off by {who}"))?)
    }

    /// What would refuse each work now, a line each, then what would hold the window at its end;
    /// whether anything would.
    pub(super) fn check(&self) -> Result<bool, Failure> {
        let mut refused = false;
        let mut line = |what: &str, problems: &[String]| {
            refused |= !problems.is_empty();
            let problems = if problems.is_empty() {
                "ready".to_owned()
            } else {
                problems.join("; ")
            };
            output::write(&format!("{what}: {problems}\n"))
        };
        for work in &self.config.works {
            let label = work.label();
            if work.is_done(self) {
                output::write(&format!("{label}: done\n"))?;
            } else {
                line(&label, &work.refusals())?;
            }
        }
        line("logins", &self.logins_barred()?)?;
        Ok(refused)
    }
}
