//! The client: whom it may tell, how long it may take, and one call.

use std::collections::{BTreeMap, BTreeSet};
use std::time::{Duration, Instant};

use ct_sys::{output, signals};
use ct_text::Json;
use ct_text::json::{self, object};
use ct_text::text::{repr, strip};

use super::counts::Counts;
use super::daily::DailyLog;
use super::error::Error;
use super::mention::Mentions;
use super::message::Own;
use super::wire::{self, Request};
use crate::actions::Ledger;
use crate::rich;

/// Seconds a call may take.
const TIMEOUT: Duration = Duration::from_secs(30);
/// The tries in all of a call that failed in transit, or that Slack failed (5xx).
pub(super) const TRIES: u32 = 4;
/// The wait before the second of them, doubled before each later one.
const TRANSIENT_WAIT: Duration = Duration::from_secs(2);
/// The one read a dry run makes too: whom it would tell.
const LOOKUP: &str = "users.lookupByEmail";
/// What stands for the time and the channel of a message that was only printed.
pub(super) const DRY: &str = "dry-run";

/// Whether the cluster tells people anything. Nobody, unless the maker of a client says
/// otherwise: a tool that forgets the cluster's medium is refused, never heard.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Tells {
    #[default]
    Nobody,
    People,
}

/// How a client is set up.
#[derive(Debug)]
pub struct Setup {
    pub tells: Tells,
    /// Print what would be sent.
    pub dry_run: bool,
    pub timeout: Duration,
    /// The administrators' record of what people are told.
    pub log: Option<DailyLog>,
    /// Each person's actions, those [`Slack::dm`] is told of.
    pub ledger: Option<Ledger>,
    pub counts: Option<Counts>,
    /// The role of each channel, by its name or ID (`slack_channels`).
    pub places: Vec<(String, String)>,
    /// The mention of the administrators' group (`<!subteam^S...>`): the one that reaches somebody
    /// where nobody is told, in the administrators' channel alone.
    pub admins: String,
    /// The time all calls together may take, from the client's making: a Slack that hangs cannot
    /// hold a run past its unit's time.
    pub budget: Option<Duration>,
}

impl Default for Setup {
    fn default() -> Self {
        Setup {
            tells: Tells::default(),
            dry_run: false,
            timeout: TIMEOUT,
            log: None,
            ledger: None,
            counts: None,
            places: Vec::new(),
            admins: String::new(),
            budget: None,
        }
    }
}

pub struct Slack {
    token: String,
    pub(super) tells: Tells,
    pub(super) dry_run: bool,
    timeout: Duration,
    pub(super) log: Option<DailyLog>,
    pub(super) ledger: Option<Ledger>,
    pub(super) counts: Option<Counts>,
    pub(super) places: Vec<(String, String)>,
    admins: Mentions,
    /// The time past which no call is made.
    deadline: Option<Instant>,
    /// Who the token is, once asked.
    pub(super) own: Option<Own>,
    pub(super) channel_ids: BTreeMap<String, String>,
    /// The roles by the channels' IDs, once looked up.
    pub(super) place_ids: BTreeMap<String, String>,
    /// The keys of the messages whose channel this client has read.
    pub(super) scanned: BTreeSet<String>,
}

impl Slack {
    pub fn new(token: &str, setup: Setup) -> Self {
        Slack {
            token: token.to_owned(),
            tells: setup.tells,
            dry_run: setup.dry_run,
            timeout: setup.timeout,
            log: setup.log,
            ledger: setup.ledger,
            counts: setup.counts,
            places: setup.places,
            admins: Some(setup.admins.as_str())
                .filter(|mention| mention.starts_with("<!subteam^"))
                .map(Mentions::of)
                .unwrap_or_default(),
            deadline: setup.budget.map(|budget| Instant::now() + budget),
            own: None,
            channel_ids: BTreeMap::new(),
            place_ids: BTreeMap::new(),
            scanned: BTreeSet::new(),
        }
    }

    pub fn tells(&self) -> Tells {
        self.tells
    }

    pub fn has_token(&self) -> bool {
        !self.token.is_empty()
    }

    pub fn counts(&self) -> Option<&Counts> {
        self.counts.as_ref()
    }

    /// A time, or what is left of the budget where that is less.
    fn within(&self, method: &str, time: Duration) -> Result<Duration, Error> {
        let Some(deadline) = self.deadline else {
            return Ok(time);
        };
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(Error::coded(
                format!("Slack {method} not sent: this run's time for Slack is spent"),
                "over_budget",
            ));
        }
        Ok(time.min(left))
    }

    /// Waits before a next try. Only the budget cuts it short, never the time one call may take.
    fn wait(&self, method: &str, time: Duration) -> Result<(), Error> {
        Ok(signals::sleep(self.within(method, time)?)?)
    }

    /// The wait before the try after so many.
    pub(super) fn wait_after(&self, method: &str, tries: u32) -> Result<(), Error> {
        self.wait(method, TRANSIENT_WAIT * 2_u32.pow(tries.saturating_sub(1)))
    }

    /// Whom a call may mention where nobody is told: the administrators' group in their own channel,
    /// or nobody would be called to what they must act on. The channel is looked up only for a call
    /// that this decides.
    fn spared(&mut self, method: &str, params: &[(&str, &str)]) -> Result<Mentions, Error> {
        let none = Mentions::default();
        let decides = self.tells == Tells::Nobody
            && !self.admins.is_empty()
            && wire::reaches_person(method, params, &none)
            && !wire::reaches_person(method, params, &self.admins);
        let channel = params.iter().find(|(name, _)| *name == "channel");
        let channel = channel.map_or("", |&(_, channel)| channel);
        Ok(if decides && self.role(channel)? == "admin" {
            self.admins.clone()
        } else {
            none
        })
    }

    /// Any method of the Web API, its answer read. The one way to Slack.
    pub fn call(&mut self, method: &str, params: &[(&str, &str)]) -> Result<Json, Error> {
        let spared = self.spared(method, params)?;
        let request = Request::permitted(self.tells, &spared, method, params)?;
        if self.dry_run && method != LOOKUP {
            print(method, &request)?;
            return Ok(object([
                ("ok", true.into()),
                ("ts", DRY.into()),
                ("channel", object([("id", DRY.into())])),
            ]));
        }
        let (mut limited, mut tries) = (false, 0);
        let body = loop {
            let why = match request.send(&self.token, self.within(method, self.timeout)?) {
                Ok(answer) if answer.is_success() => match wire::read(&answer) {
                    Ok(body) => break body,
                    Err(why) => why,
                },
                Ok(answer) => {
                    let limits = answer.status == 429 && !limited;
                    if let Some(wait) = wire::retry_after(&answer).filter(|_| limits) {
                        limited = true;
                        self.wait(method, wait)?;
                        continue;
                    }
                    let why = wire::failed(&answer);
                    if answer.status < 500 {
                        return Err(Error::refused(format!("Slack {method} failed: {why}")));
                    }
                    why
                }
                Err(why) => why,
            };
            tries += 1;
            if !request.is_repeatable() || tries >= TRIES {
                return Err(Error::NoAnswer(format!("Slack {method} failed: {why}")));
            }
            self.wait_after(method, tries)?;
        };
        if body.as_map().is_none() {
            return Err(Error::refused(format!(
                "Slack {method} failed: the answer is not a JSON object"
            )));
        }
        let error = body.get("error");
        if !body.get("ok").truthy() && error.as_str() != Some("users_not_found") {
            let code = wire::as_said(error);
            let more = body.find("response_metadata").map(wire::as_said);
            return Err(Error::coded(
                format!("Slack {method} failed: {code} {}", more.unwrap_or_default()),
                code,
            ));
        }
        Ok(body)
    }

    /// The scopes Slack granted this token. The app's settings decide them, not its manifest's
    /// file, so one a feature needs can be missing until the app is installed anew.
    pub fn granted_scopes(&self) -> Result<BTreeSet<String>, Error> {
        const METHOD: &str = "auth.test";
        let failed = |why: &str| Error::refused(format!("Slack {METHOD} failed: {why}"));
        let request = Request::permitted(self.tells, &Mentions::default(), METHOD, &[])?;
        let answer = request
            .send(&self.token, self.within(METHOD, self.timeout)?)
            .map_err(|why| failed(&why))?;
        if !answer.is_success() {
            return Err(failed(&wire::failed(&answer)));
        }
        let body = wire::read(&answer).map_err(|why| failed(&wire::raised(&why)))?;
        if !body.get("ok").truthy() {
            let why = if body.as_map().is_some() {
                body.get("error")
            } else {
                &body
            };
            return Err(failed(&wire::as_said(why)));
        }
        let Some(header) = answer.header("x-oauth-scopes") else {
            return Err(Error::refused(
                "Slack auth.test answered without the token's scopes (x-oauth-scopes)",
            ));
        };
        let scopes = header.split(',').map(strip);
        Ok(scopes
            .filter(|scope| !scope.is_empty())
            .map(str::to_owned)
            .collect())
    }
}

/// What a dry run would have sent, as a person reads it.
fn print(method: &str, request: &Request<'_>) -> Result<(), Error> {
    let mut out = format!(
        "--- {method} {} thread={}\n",
        request.param("channel"),
        request.param("thread_ts")
    );
    // The blocks are this client's own writing.
    let blocks = json::parse(request.param("blocks")).unwrap_or_default();
    for block in blocks.items() {
        let shown = rich::read(std::slice::from_ref(block));
        out.push_str(if shown.is_empty() { RULE } else { &shown });
        out.push('\n');
    }
    if !request.has("blocks") {
        out.push_str(request.param("text"));
        out.push('\n');
    }
    out.push('\n');
    Ok(output::write(&out)?)
}

/// What a block without a text is printed as.
const RULE: &str = "----------------------------------------";

impl std::fmt::Debug for Slack {
    /// Without the token.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Slack")
            .field("token", &repr("..."))
            .field("tells", &self.tells)
            .field("dry_run", &self.dry_run)
            .finish_non_exhaustive()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_token_is_never_shown() {
        let slack = Slack::new("xoxb-hidden", Setup::default());
        assert!(!format!("{slack:?}").contains("hidden"));
    }
}
