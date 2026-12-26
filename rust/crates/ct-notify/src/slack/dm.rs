//! A message to one person, and the record of it.

use ct_sys::output;
use ct_sys::time;
use ct_text::Json;
use ct_text::json::{Map, object};

use super::client::{Slack, Tells};
use super::counts::{Outcome, as_raised};
use super::daily::Logged;
use super::error::{Error, Undelivered};
use super::post::given;
use crate::rich::Content;
use crate::rich::inline::identifier;

/// How long a looked-up member ID is trusted, in seconds.
const MEMBER_TTL: f64 = 86400.0;

/// Whether the administrators' log holds a message.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Log {
    #[default]
    Kept,
    /// The person's own business: in the journal alone.
    Not,
}

/// A message for a person.
#[derive(Debug, Clone, Default)]
pub struct Dm<'a> {
    /// Their member ID, "" for one not linked to Slack.
    pub member: &'a str,
    pub login: &'a str,
    /// What it is about: a key of the notices' kinds, or a word of the sender's.
    pub kind: &'a str,
    pub text: &'a str,
    /// None of them: the text's own.
    pub blocks: &'a [Json],
    pub log: Log,
    /// An earlier message, for a reply in its thread.
    pub thread_ts: Option<&'a str>,
    /// The actions of rules on the person it is of, (rule, key) each.
    pub events: &'a [(String, String)],
}

/// Where a message went; empty for a notice that was only recorded.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Sent {
    pub channel: String,
    pub ts: String,
}

impl Slack {
    /// A member's DM channel: where [`Slack::dm`] sends, and where an operator's preview goes.
    pub fn dm_channel(&mut self, member: &str) -> Result<String, Error> {
        let opened = self.call("conversations.open", &[("users", member)])?;
        Ok(opened.dig(&["channel", "id"]).text().to_owned())
    }

    /// Tells a person; where it went, once Slack confirmed it, so that no caller records a person
    /// as told by a message nobody received. A client that tells nobody writes the notice into the
    /// log and sends none. The actions it is of go to the person's own record first, whatever
    /// comes of the message.
    pub fn dm(&mut self, dm: &Dm<'_>) -> Result<Sent, Error> {
        if let Some(ledger) = self.ledger.as_ref().filter(|_| !dm.events.is_empty())
            && !self.dry_run
            && let Err(failure) = ledger.add(dm.login, dm.events, time::now())
        {
            output::say(&format!(
                "slack: the {} actions of {} were not kept: {}",
                dm.kind,
                dm.login,
                as_raised(&failure)
            ));
        }
        let content = Content::new(dm.text, given(dm.blocks));
        match self.tells {
            Tells::Nobody => self.record_unsent(dm.kind, dm.login, &content, dm.log),
            Tells::People => self.tell(dm, &content),
        }
    }

    /// Logs a notice that nobody is sent, on any client: what a rule would have said of a thing it
    /// did nothing about.
    pub fn record(
        &mut self,
        kind: &str,
        login: &str,
        text: &str,
        blocks: &[Json],
    ) -> Result<Sent, Error> {
        let content = Content::new(text, given(blocks));
        self.record_unsent(kind, login, &content, Log::Kept)
    }

    /// The log is all there is of such a notice: one that fails is an error, and the caller's next
    /// run tries again; with none, no notice was made.
    fn record_unsent(
        &mut self,
        kind: &str,
        login: &str,
        content: &Content,
        log: Log,
    ) -> Result<Sent, Error> {
        if log == Log::Not || self.log.is_none() {
            return Err(Error::NotDelivered {
                said: format!("this cluster tells no one: no {kind} notice to {login}"),
                why: Undelivered::TellsNobody,
            });
        }
        if self.dry_run {
            output::write(&format!("notice {kind} {login}: {}\n", content.text))?;
            return Err(Error::NotDelivered {
                said: format!("dry run: the {kind} notice about {login} was printed"),
                why: Undelivered::DryRun,
            });
        }
        if let Err(error) = self.log_notice(kind, login, content, Logged::NotSent) {
            self.count_dm(kind, Outcome::LogFailed);
            if error.is_stop() {
                return Err(error);
            }
            return Err(Error::refused(format!(
                "the {kind} notice about {login} was not recorded: {error}"
            )));
        }
        self.count_dm(kind, Outcome::Recorded);
        journal(&format!("notice {kind} {login} recorded"));
        Ok(Sent::default())
    }

    fn tell(&mut self, dm: &Dm<'_>, content: &Content) -> Result<Sent, Error> {
        let (kind, login) = (dm.kind, dm.login);
        if dm.member.is_empty() {
            if let Some(counts) = self.counts.as_ref().filter(|_| !self.dry_run) {
                counts.unlinked(kind, login);
            }
            return Err(Error::NotDelivered {
                said: format!("{login} is not linked to Slack: the {kind} DM reached no one"),
                why: Undelivered::Unlinked,
            });
        }
        let sent = self.dm_channel(dm.member).and_then(|channel| {
            let ts = self.send(&channel, content, dm.thread_ts, None)?;
            Ok(Sent { channel, ts })
        });
        let sent = sent.inspect_err(|_| self.count_dm(kind, Outcome::Failed))?;
        if self.dry_run {
            return Err(Error::NotDelivered {
                said: format!("dry run: the {kind} DM to {login} was printed, not sent"),
                why: Undelivered::DryRun,
            });
        }
        self.count_dm(kind, Outcome::Sent);
        journal(&format!("dm {kind} {login} {} {}", sent.channel, sent.ts));
        if dm.log == Log::Kept && self.log.is_some() {
            self.log_sent(dm, content, &sent)?;
        }
        Ok(sent)
    }

    /// Logs a message that was sent. A log that fails is said, and never undoes or repeats it.
    fn log_sent(&mut self, dm: &Dm<'_>, content: &Content, sent: &Sent) -> Result<(), Error> {
        let (kind, login) = (dm.kind, dm.login);
        let place = [
            ("channel", sent.channel.as_str()),
            ("message_ts", sent.ts.as_str()),
        ];
        let logged = self.call("chat.getPermalink", &place).and_then(|answer| {
            let link = answer.get("permalink").text();
            self.log_notice(kind, login, content, Logged::Sent(link))
        });
        let Err(error) = logged else {
            return Ok(());
        };
        if error.is_stop() {
            return Err(error);
        }
        self.count_dm(kind, Outcome::LogFailed);
        output::say(&format!(
            "slack: the DM to {login} ({kind}) was sent; logging it failed: {error}"
        ));
        Ok(())
    }

    fn count_dm(&self, kind: &str, outcome: Outcome) {
        if let Some(counts) = self.counts.as_ref().filter(|_| !self.dry_run) {
            counts.add(kind, outcome);
        }
    }

    /// A login's member ID, "" where it is not known: from the map of the roster (an ID, or an
    /// address to look up), else by `<login>@<domain>`. The cache is the caller's to keep, as it
    /// stands in its state file; it holds an answer for a day, but never over an ID the map now
    /// gives. A client that tells nobody looks nobody up.
    pub fn member(
        &mut self,
        login: &str,
        members: &Map,
        domain: &str,
        cache: &mut Map,
    ) -> Result<String, Error> {
        let mapped = members.get(login).map(Json::text).unwrap_or_default();
        let target = match (mapped, domain) {
            ("", "") => String::new(),
            ("", domain) => format!("{login}@{domain}"),
            (mapped, _) => mapped.to_owned(),
        };
        let is_id = identifier(&target, &['U', 'W']).is_some();
        if self.tells == Tells::Nobody && !is_id {
            return Ok(String::new());
        }
        if let Some(hit) = cache.get(login).filter(|hit| hit.truthy()) {
            let id = hit.get("id").text();
            let checked = hit.get("checked").as_float().unwrap_or(f64::MIN);
            if checked > time::now() - MEMBER_TTL && !(is_id && id != target) {
                return Ok(id.to_owned());
            }
        }
        let found = if is_id {
            target
        } else if target.contains('@') && self.has_token() {
            let answer = self.call("users.lookupByEmail", &[("email", &target)])?;
            answer.dig(&["user", "id"]).text().to_owned()
        } else {
            String::new()
        };
        let answer = object([
            ("id", found.as_str().into()),
            ("checked", time::now().into()),
        ]);
        cache.insert(login, answer);
        Ok(found)
    }
}

/// A line in the journal of what was sent. Where it cannot be written (its reader is gone, the
/// disk is full) nothing is said to have failed: the message went, and a caller told otherwise
/// would send it again.
fn journal(line: &str) {
    drop(output::write(&format!("{line}\n")));
}
