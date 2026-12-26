//! A record the administrators open only when they want it: one message a day, its entries in its
//! thread.

use ct_sys::time;
use ct_text::Json;
use ct_text::json::Map;

use super::error::Error;
use super::message::{Message, mark, marked, seconds};
use super::post::{Class, Post};
use super::text::escape;
use super::{Slack, Undelivered};
use crate::cards::{self, DayLog};
use crate::rich::{self, Content};

/// The mark of a logged notice's replies, which the day message's count and people come from.
const DM_LOGGED: &str = "cluster_dm_logged";
/// How often the count is read again after an edit, while another sender's edit races it.
const RECOUNT: usize = 3;

/// One reply of an entry.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Reply {
    pub text: String,
    /// None of them: the text's own.
    pub blocks: Vec<Json>,
    pub attachments: Vec<Json>,
    /// What its mark says beside its part: of whom the entry is, where it came from.
    pub origin: Map,
}

/// A day log of a channel. Slack holds it all: the day's message is found by its mark and the
/// count is the marked replies under it, so any number of senders on any host share them. No
/// entry mentions anyone, so the channel's alerts stay on top.
#[derive(Debug, Clone)]
pub struct DailyLog {
    channel: String,
    log: DayLog,
    /// The mark of its entries' replies.
    logged: String,
    id: Option<String>,
}

impl DailyLog {
    pub fn new(channel: &str, log: DayLog, logged: &str) -> Self {
        DailyLog {
            channel: channel.to_owned(),
            log,
            logged: logged.to_owned(),
            id: None,
        }
    }

    /// The record of what people are told: each DM as the person got it or, on a cluster that
    /// tells no one, the notice nobody was sent.
    pub fn of_notices(channel: &str) -> Self {
        DailyLog::new(channel, DayLog::Notices, DM_LOGGED)
    }

    /// The day's message, by the marks of its entries' first replies.
    fn title(&self, day: &str, entries: &[Json]) -> (String, Vec<Json>) {
        let mut people = Vec::new();
        if self.log == DayLog::Notices {
            people.extend(entries.iter().filter_map(|entry| {
                let [login, kind] = ["login", "kind"].map(|key| entry.get(key).text());
                let named = !login.is_empty() && !kind.is_empty();
                named.then(|| (login.to_owned(), kind.to_owned()))
            }));
        }
        cards::day_log(self.log, day, entries.len(), &cards::by_person(&people))
    }

    /// Puts an entry under today's message, in order.
    pub fn record(
        &mut self,
        slack: &mut Slack,
        entry: &[Reply],
        now: Option<i64>,
    ) -> Result<(), Error> {
        let today = time::local(now.unwrap_or_else(time::seconds_now)).date();
        let start = time::midnight(today);
        let day = time::day(today.at(0, 0, 0, 0));
        let channel = match &self.id {
            Some(id) => id.clone(),
            None => slack.channel_id(&self.channel)?,
        };
        self.id = Some(channel.clone());
        let ts = self.day_message(slack, &channel, &day, start)?;
        for (part, reply) in (0_i64..).zip(entry) {
            let mut payload = Map::from_iter([("part", Json::from(part))]);
            let origin = reply.origin.iter();
            payload.extend(origin.map(|(key, value)| (key, value.clone())));
            slack.post(&Post {
                channel: &channel,
                text: &reply.text,
                blocks: &reply.blocks,
                thread_ts: Some(&ts),
                metadata: Some(mark(&self.logged, payload)),
                attachments: &reply.attachments,
                ..Post::default()
            })?;
        }
        self.count(slack, &channel, &ts, &day)
    }

    /// The time of the day's message: the bot's oldest marked for it, else one posted now. A
    /// second one another sender posted meanwhile gives way to the older before any reply is
    /// under it.
    fn day_message(
        &self,
        slack: &mut Slack,
        channel: &str,
        day: &str,
        start: i64,
    ) -> Result<String, Error> {
        let key = format!("{} {day}", self.log.key());
        let since = Some(ct_text::number::float(start));
        if let Some(oldest) = oldest(slack.find(channel, &key, None, since)?) {
            return Ok(oldest);
        }
        let (text, blocks) = self.title(day, &[]);
        let mine = slack.post(&Post {
            channel,
            text: &text,
            blocks: &blocks,
            metadata: Some(marked(&key, 0, &Map::new())),
            class: Some(Class::Log),
            ..Post::default()
        })?;
        let mut standing = slack.find(channel, &key, None, since)?;
        standing.push(mine.clone());
        let oldest = oldest(standing).unwrap_or_else(|| mine.clone());
        if oldest != mine {
            slack.delete(channel, &mine)?;
        }
        Ok(oldest)
    }

    /// Sets the day's message to the entries under it, and reads them again after: a sender that
    /// counted earlier and wrote later is outdone.
    fn count(&self, slack: &mut Slack, channel: &str, ts: &str, day: &str) -> Result<(), Error> {
        let mut written = None;
        for _ in 0..RECOUNT {
            let replies = slack.replies(channel, ts)?;
            let entries: Vec<Json> = replies.iter().filter_map(|r| self.first(r)).collect();
            if written.as_ref() == Some(&entries) {
                break;
            }
            let (text, blocks) = self.title(day, &entries);
            slack.update(channel, ts, &text, &blocks, None, None)?;
            written = Some(entries);
        }
        Ok(())
    }

    /// What the mark of an entry's first reply holds; None for any other message.
    fn first(&self, reply: &Message) -> Option<Json> {
        let payload = reply.payload_of(&self.logged)?;
        if !payload.truthy() {
            return Some(Json::Map(Map::from_iter([("part", Json::Int(0))])));
        }
        let part = payload.find("part").and_then(Json::as_float);
        (payload.find("part").is_none() || part == Some(0.0)).then(|| payload.clone())
    }
}

/// The earliest of some times, the first of equal ones.
fn oldest(found: Vec<String>) -> Option<String> {
    found
        .into_iter()
        .min_by(|a, b| seconds(a).total_cmp(&seconds(b)))
}

/// Whether a logged notice reached its person.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Logged<'a> {
    /// The link to it, "" for none.
    Sent(&'a str),
    /// The cluster tells no one: it is about them and reached nobody.
    NotSent,
}

/// The replies that log a notice: what kind and whom to, then the notice as it is.
pub fn dm_log_entry(kind: &str, login: &str, content: &Content, logged: Logged<'_>) -> Vec<Reply> {
    let (kind, login) = (escape(kind), escape(login));
    let head = match logged {
        Logged::NotSent => format!("`{kind}` about **{login}** (not sent)"),
        Logged::Sent("") => format!("`{kind}` to **{login}**"),
        Logged::Sent(link) => format!("`{kind}` to **{login}**  <{link}|open>"),
    };
    let mut out = copies(&head, &[]);
    out.push(copy(&head, &content.text, &content.blocks));
    out
}

/// A record's replies: a line of the Markdown, then a copy of each message as a reply of its own
/// in which no mention rings. Slack took the original as it was, so it takes the copy, whatever
/// its limits: copies merged into one message were refused.
pub fn copies(head: &str, messages: &[&Message]) -> Vec<Reply> {
    let mut out = vec![Reply {
        text: rich::plain(head),
        blocks: rich::blocks(head),
        ..Reply::default()
    }];
    out.extend(messages.iter().map(|m| copy(head, m.text(), m.blocks())));
    out
}

/// One message as a reply; the text of one that has none is the record's line.
fn copy(head: &str, text: &str, blocks: &[Json]) -> Reply {
    let said = rich::quiet_text(text);
    let blocks = if blocks.is_empty() {
        let shown = if text.is_empty() { "(empty)" } else { text };
        rich::quiet(&rich::blocks(&escape(shown)))
    } else {
        rich::quiet(blocks)
    };
    Reply {
        text: if said.is_empty() {
            rich::plain(head)
        } else {
            said
        },
        blocks,
        ..Reply::default()
    }
}

impl Slack {
    /// Writes a notice into the log, its first reply saying of whom and what it is.
    pub(super) fn log_notice(
        &mut self,
        kind: &str,
        login: &str,
        content: &Content,
        logged: Logged<'_>,
    ) -> Result<(), Error> {
        // The log speaks through this client, so it is out of it meanwhile.
        let Some(mut log) = self.log.take() else {
            return Err(Error::NotDelivered {
                said: format!("this cluster tells no one: no {kind} notice to {login}"),
                why: Undelivered::TellsNobody,
            });
        };
        let mut entry = dm_log_entry(kind, login, content, logged);
        if let Some(first) = entry.first_mut() {
            first.origin = Map::from_iter([("kind", Json::from(kind)), ("login", login.into())]);
        }
        let recorded = log.record(self, &entry, None);
        self.log = Some(log);
        recorded
    }
}
