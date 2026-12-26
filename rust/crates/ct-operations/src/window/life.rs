//! A window's life: its looks before the start, its run, and its end, whichever way it comes.

use ct_sys::exits::{CANNOT_RUN, Failure, OK};

use super::host;
use super::metrics;
use super::moment::Moment;
use super::run::Run;
use super::sessions::to_end;
use super::state::{Key, Phase};
use super::stop::Stop;
use super::text;
use super::works::Work;
use crate::ended;

/// Seconds before the end within which a work that begins extends the window.
const NEAR: f64 = 600.0;

impl Run<'_> {
    /// One look of the timer: the notices, the run when its time has come, the metrics.
    pub(super) fn tick(&mut self) -> Result<u8, Failure> {
        if self.config.rehearsal {
            return Err(Failure::CannotRun(
                "a rehearsal runs its works alone (the works command)".to_owned(),
            ));
        }
        let status = if self.is_set() && !self.state.is_over() {
            self.live()?
        } else {
            OK
        };
        metrics::write(self)?;
        Ok(status)
    }

    fn live(&mut self) -> Result<u8, Failure> {
        let now = Moment::now();
        if !self.state.is_under_way() {
            if now < self.start {
                self.remind()?;
                self.notify()?;
            } else if now < self.end() {
                return self.run();
            }
            return Ok(OK);
        }
        if now >= self.end() {
            // Slurm ended the reservation then, whatever the run was at.
            return self.lapse();
        }
        if self.lacks_go_ahead() {
            self.lost()?;
        } else if now < self.start {
            // The clock went back.
        } else if self.state.is(Phase::Held) {
            self.keep_held()?;
        } else if self.state.is(Phase::Running) && self.state.flag(Key::Carried) {
            // A reboot or a fault cut it short.
            return self.works_now(Rest::AsItStands);
        } else if !self.state.is(Phase::Waiting) {
            return self.run();
        }
        Ok(OK)
    }

    /// The window at its start. Only a confirmed window takes anything; on report nothing is
    /// taken, so none is needed.
    fn run(&mut self) -> Result<u8, Failure> {
        if self.lacks_go_ahead() {
            return self.call_off();
        }
        if !self.state.flag(Key::Prepared) {
            self.enter(Phase::Running, "")?;
            match self.prepare() {
                Ok(()) => {}
                Err(Stop::Refused(why)) => {
                    self.log(&why)?;
                    return Ok(CANNOT_RUN);
                }
                Err(stop) => return Err(self.fault(stop)?),
            }
        }
        let hand: Vec<&str> = self.config.works.iter().filter_map(Work::by_hand).collect();
        if self.config.armed && hand.is_empty() {
            return self.works_now(Rest::AsItStands);
        }
        if !self.state.is(Phase::Waiting) {
            let whose = if hand.is_empty() {
                "its works are not armed: ".to_owned()
            } else {
                let hand = hand.join("; ");
                format!("its works are the administrators': {hand}. Once done, ")
            };
            let (start, command) = (&self.config.start, &self.config.command);
            self.call(&format!(
                "Maintenance window {start} is open, every job stopped, and {whose}run \
                 `{command} works`."
            ))?;
            self.enter(Phase::Waiting, "")?;
        }
        Ok(OK)
    }

    /// The start: said, then the jobs the works need gone are cancelled. The sessions a work needs
    /// ended are its own to end, where its order asks.
    fn prepare(&mut self) -> Result<(), Stop> {
        if self.config.acts() {
            self.take("close the cluster", None)?;
        }
        self.say(&text::started(&self.config.title, self.start, self.end()))?;
        self.cancel_jobs(&self.need())?;
        self.state.set(Key::Prepared, true);
        Ok(self.save()?)
    }

    /// Each work in order, up to the first that is skipped: what one could not have, a later one
    /// may rely on. A work is carried only once Slurm, read again, lists none of the jobs it needs
    /// gone: a work that went on regardless would move a directory under a running job. On report
    /// none is carried: each is listed with what it would meet now.
    fn carry(&mut self) -> Result<(), Stop> {
        let config = self.config;
        for work in &config.works {
            let label = work.label();
            if work.is_done(self) {
                if config.acts() {
                    self.log(&format!("{label}: done already"))?;
                }
                continue;
            }
            if !config.acts() {
                let (mode, met) = (config.mode, self.meets(work)?.join("; "));
                self.step(&format!("work {label}: on {mode}, not carried"))?;
                let met = if met.is_empty() {
                    met
                } else {
                    format!(" ({met})")
                };
                self.state
                    .skip(&label, &format!("on {mode}, not carried{met}"));
                continue;
            }
            self.extend_near_the_end()?;
            self.step(&format!("work {label}"))?;
            match self.carry_one(work, &label) {
                Err(Stop::Skip(why) | Stop::Refused(why)) => {
                    self.log(&format!("{label}: skipped: {why}"))?;
                    self.state.skip(&label, &why);
                    return Ok(());
                }
                done => done?,
            }
        }
        Ok(())
    }

    fn carry_one(&mut self, work: &Work, label: &str) -> Result<(), Stop> {
        if let Some(running) = self.unstopped(&work.jobs())? {
            return Err(Stop::Skip(format!("not carried: {running}")));
        }
        let leave = self.take(&format!("carry {label}"), None)?;
        work.carry(self, &leave)
    }

    /// Before each work: one begun near the window's end first extends it, and says so, so that the
    /// end people read is never one already gone while a work runs.
    fn extend_near_the_end(&mut self) -> Result<(), Stop> {
        if self.config.rehearsal || self.may_not_take(None).is_some() {
            return Ok(());
        }
        if Moment::now() < self.end().plus(-NEAR) {
            return Ok(());
        }
        let until = self.end().plus(self.config.extension);
        if self.extend(until)? {
            self.say(&text::extended(&self.config.title, until))?;
            metrics::write(self)?;
        }
        Ok(())
    }

    /// What a work would meet now: the jobs still running that it needs gone, the sessions it
    /// would end, what would refuse it.
    pub(super) fn meets(&self, work: &Work) -> Result<Vec<String>, Failure> {
        let mut seen: Vec<String> = self.unstopped(&work.jobs())?.into_iter().collect();
        if let Some(keep) = work.keeps().filter(|_| !self.config.rehearsal) {
            match host::logged_in() {
                None => seen.push("loginctl did not list who is logged in".to_owned()),
                Some(users) => match to_end(users, keep) {
                    Err(error) => seen.push(format!("{error}: no login session would end")),
                    Ok(ends) if ends.is_empty() => {}
                    Ok(ends) => {
                        let mut logins: Vec<String> =
                            ends.into_iter().map(|(_, login)| login).collect();
                        logins.sort_unstable();
                        let logins = logins.join(", ");
                        seen.push(format!("the login sessions of {logins} would end"));
                    }
                },
            }
        }
        seen.extend(work.refusals());
        Ok(seen)
    }

    /// The end of the window: a proof that logins work, the cluster opened, and what was done and
    /// what not said. A hold passes up: the caller keeps the cluster closed.
    fn finish(&mut self) -> Result<(), Stop> {
        self.save()?;
        self.take_back()?;
        let barred = self.logins_barred()?;
        if !barred.is_empty() {
            return Err(Stop::Hold(barred.join("; ")));
        }
        self.open()?;
        let skipped = self.state.skipped();
        let config = self.config;
        let undone = config.works.iter().filter(|work| {
            !work.is_done(self) || skipped.iter().any(|(label, _)| *label == work.label())
        });
        let undone: Vec<String> = undone.map(Work::label).collect();
        self.say(&text::ended(&config.title, Moment::now()))?;
        let reasons: Vec<String> = skipped
            .iter()
            .map(|(label, why)| format!("{label}: {why}"))
            .collect();
        let reasons = reasons.join("; ");
        let notes = self.state.notes().join("; ");
        if !undone.is_empty() || !notes.is_empty() {
            let left = match (undone.join(", "), reasons.as_str()) {
                (left, _) if left.is_empty() => left,
                (left, "") => format!(" Not done: {left}."),
                (left, reasons) => format!(" Not done: {left} ({reasons})."),
            };
            let notes = Some(notes).filter(|notes| !notes.is_empty());
            let notes = notes.map(|notes| format!(" Notes: {notes}."));
            let (start, notes) = (&config.start, notes.unwrap_or_default());
            let said =
                format!("Maintenance window {start}: ended, the cluster is open.{left}{notes}");
            self.call(&said)?;
        }
        let phase = if undone.is_empty() {
            Phase::Done
        } else {
            Phase::Skipped
        };
        Ok(self.enter(phase, &reasons)?)
    }

    /// Takes back what a run that was cut off left half done.
    pub(super) fn take_back(&mut self) -> Result<(), Failure> {
        let config = self.config;
        config.works.iter().try_for_each(|work| work.finish(self))
    }

    /// Whether `works` would carry nothing: the works began before, so what is left is the proof of
    /// logins and the opening, which take nothing.
    pub(super) fn only_finishes(&self) -> bool {
        (self.state.is(Phase::Running) || self.state.is(Phase::Held))
            && self.state.flag(Key::Carried)
    }

    /// The works and the finish. Never carries a work twice: a run interrupted after the works
    /// began only finishes, as does one asked to.
    pub(super) fn works_now(&mut self, rest: Rest) -> Result<u8, Failure> {
        let finishes = rest == Rest::Finish || self.only_finishes();
        self.enter(Phase::Running, "")?;
        let done = if finishes {
            self.finish()
        } else {
            self.carry_and_finish()
        };
        match done {
            Ok(()) => return Ok(OK),
            // Its start: nothing was taken, the next look goes on from here.
            Err(Stop::Refused(why)) => self.log(&why)?,
            Err(Stop::Unanswered(why)) => {
                self.call(&format!(
                    "Maintenance window {} is over, but {why}: the cluster is not said open until \
                     it does, and every look asks again.",
                    self.config.start
                ))?;
                self.save()?;
            }
            Err(Stop::Hold(why)) => self.hold(&why)?,
            // A fault of this tool: closed and said, never half open.
            Err(stop) => return Err(self.fault(stop)?),
        }
        Ok(CANNOT_RUN)
    }

    fn carry_and_finish(&mut self) -> Result<(), Stop> {
        // An administrator's `works` on a window whose start never ran stops first what the works
        // need stopped, as the start would have.
        if !self.state.flag(Key::Prepared) && !self.config.rehearsal {
            self.prepare()?;
        }
        self.state.set(Key::Carried, true);
        self.save()?;
        self.carry()?;
        self.finish()
    }

    /// Holds the window for a failure nobody planned for; what ends the program then.
    fn fault(&mut self, stop: Stop) -> Result<Failure, Failure> {
        let failure = stop.failure();
        if !Stop::is_last(&failure) {
            self.hold(&ended::raised(&failure))?;
        }
        Ok(failure)
    }

    /// Closed until an administrator: the window's end far out, the administrators called. One that
    /// may take nothing more (past its end), or has no reservation of its own (a rehearsal), is not
    /// closed for longer.
    fn hold(&mut self, why: &str) -> Result<(), Failure> {
        self.log(&format!("held: {why}"))?;
        let ends = self.may_not_take(Some("scontrol"));
        if ends.is_none() && self.keep_closed()? {
            self.say(&text::held(&self.config.title))?;
        }
        let (start, command) = (&self.config.start, &self.config.command);
        let ends = ends.map(|ends| format!("Its reservation is not extended: {ends}. "));
        let ends = ends.unwrap_or_default();
        self.call(&format!(
            "Maintenance window {start} is HELD: {why}. {ends}After seeing to it, run `{command} \
             works` to finish and open."
        ))?;
        self.enter(Phase::Held, why)
    }

    /// The end moved a hold's length from now; whether it moved.
    fn keep_closed(&mut self) -> Result<bool, Failure> {
        let until = Moment::now().plus(self.config.hold);
        self.extend(until).map_err(Stop::failure)
    }

    /// The end of a held window kept ahead of the clock, however long it is held. Nothing is said
    /// again; the alert stands.
    fn keep_held(&mut self) -> Result<(), Failure> {
        let near = Moment::now() >= self.end().plus(-self.config.hold / 2.0);
        if near && self.may_not_take(None).is_none() {
            self.keep_closed()?;
        }
        Ok(())
    }

    /// The start of a window nobody confirmed: nothing stopped, nothing done, the reservation
    /// removed and the cluster said open. A reservation that cannot be removed leaves the phase
    /// as it is, so the next look tries again.
    fn call_off(&mut self) -> Result<u8, Failure> {
        let (start, command) = (&self.config.start, &self.config.command);
        match self.open() {
            Ok(()) => {}
            Err(Stop::Hold(why) | Stop::Unanswered(why)) => {
                self.call(&format!(
                    "Maintenance window {start} was never confirmed and is called off, but {why}."
                ))?;
                return Ok(CANNOT_RUN);
            }
            Err(stop) => return Err(stop.failure()),
        }
        self.say(&text::called_off(&self.config.title))?;
        self.call(&format!(
            "Maintenance window {start} was never confirmed (`{command} confirm`) and is called \
             off: nothing was stopped or done, and the cluster is open. Set a new window in the \
             schedule and tell people."
        ))?;
        self.enter(Phase::Unconfirmed, "never confirmed")?;
        Ok(OK)
    }

    /// What of the window was done and what was not, for the administrators.
    pub(super) fn stands(&self) -> String {
        let start = if self.state.flag(Key::Prepared) {
            "Its start ran: the jobs its works need gone were cancelled."
        } else if self.state.is_under_way() {
            "Its start was cut short: some of the jobs its works need gone may be cancelled."
        } else {
            "Nothing was stopped."
        };
        let of = |done: bool, none: &str| {
            let works = self.config.works.iter();
            let works = works.filter(|work| work.is_done(self) == done);
            let works: Vec<String> = works.map(Work::label).collect();
            if works.is_empty() {
                none.to_owned()
            } else {
                works.join(", ")
            }
        };
        let (done, left) = (of(true, "no work"), of(false, "nothing"));
        format!("{start} Done: {done}. Not done: {left}.")
    }

    /// A window under way without a go-ahead for what it is now: it takes nothing more, and stays
    /// closed until the end that was confirmed, for a work may be half done on the nodes. The
    /// administrators are told once for each such window.
    fn lost(&mut self) -> Result<(), Failure> {
        let window = self.window();
        if *self.state.get(Key::Lost) == window {
            return Ok(());
        }
        let (start, command) = (&self.config.start, &self.config.command);
        let (end, stands) = (self.state.end(), self.stands());
        self.call(&format!(
            "Maintenance window {start} is under way and not confirmed as it is set now: nothing \
             more is stopped, ended, carried or extended, and the cluster stays closed until {end}, \
             then opens. {stands} `{command} confirm` goes on with it as it is now, `{command} \
             call-off` opens the cluster."
        ))?;
        self.state.set(Key::Lost, window);
        self.save()
    }

    /// The end of a window that came with its works never run or never said done, its run cut
    /// short, or its go-ahead gone: finished as it stands, and the cluster open. Those under way
    /// with a work extend the window; nobody is kept out for a work nobody is doing.
    fn lapse(&mut self) -> Result<u8, Failure> {
        let by_hand = self
            .config
            .works
            .iter()
            .any(|work| work.by_hand().is_some());
        let note = if self.lacks_go_ahead() {
            format!(
                "the window's end came and it was not confirmed as it is set now, so nothing more \
                 was taken. {}",
                self.stands()
            )
        } else if !self.state.is(Phase::Waiting) {
            format!(
                "the window's end came on a run that was cut short or held. {}",
                self.stands()
            )
        } else if by_hand {
            format!(
                "the window's end came before the administrators said their work done, and the \
                 cluster opened: a node still rebooting or down takes no job until it is back and \
                 healthy, and one left half through the work is yours to drain; a work under way \
                 keeps the cluster closed with `{} extend MINUTES`",
                self.config.command
            )
        } else {
            "the window's end came and its works were never run".to_owned()
        };
        self.note(&note)?;
        self.works_now(Rest::Finish)
    }
}

/// How much of the run is left to do.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Rest {
    /// The works, unless they began before, then the finish.
    AsItStands,
    /// The finish alone.
    Finish,
}
