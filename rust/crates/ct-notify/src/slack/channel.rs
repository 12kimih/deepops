//! What stands in a channel: read, found again, pinned, deleted, recorded under a message.

use std::collections::{BTreeMap, HashSet};
use std::ops::ControlFlow;

use ct_sys::{output, time};
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::Map;
use ct_text::number::truncate;

use super::Slack;
use super::daily::{Reply, copies};
use super::error::Error;
use super::mention::said;
use super::message::{Message, Own, RECORD, mark, marked};
use super::post::Post;

/// The page of a list read with a cursor: Slack recommends 100 to 200. One may hold fewer and
/// still not be the last.
const PAGE: &str = "200";

/// A message the bot keeps with something missing.
#[derive(Debug, Clone, PartialEq)]
pub struct Lacking {
    pub key: String,
    pub lacks: Vec<String>,
    pub posted: f64,
}

/// A kind of kept message that a channel's pins show the newest of.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PinKind<'a> {
    /// The first word of its messages' keys ([`Message::family`]).
    pub family: &'a str,
    /// Whether one of it is to stand pinned.
    pub is_on: bool,
    /// The titles its messages had: while none of it is kept yet, the newest post of one of them is
    /// taken for it.
    pub titles: &'a [String],
}

/// What was done, or None for what Slack refused, which is said. A fault of this host, or a stop
/// asked for, is given on.
fn or_say<T>(done: Result<T, Error>, what: &str) -> Result<Option<T>, Error> {
    match done {
        Ok(done) => Ok(Some(done)),
        Err(error @ Error::Host(_)) => Err(error),
        Err(error) => {
            output::say(&format!("slack: {what}: {error}"));
            Ok(None)
        }
    }
}

impl Slack {
    /// Goes through the items of a list Slack pages, until one ends it. Only an empty cursor ends
    /// the list. A page that cannot be read is an error, and so is a next page read before, which
    /// would be read again without end: a list cut short is never taken for the whole.
    fn each<T>(
        &mut self,
        method: &str,
        key: &str,
        params: &[(&str, &str)],
        mut look: impl FnMut(Json) -> ControlFlow<T>,
    ) -> Result<Option<T>, Error> {
        let mut cursor = String::new();
        let mut read = HashSet::new();
        loop {
            let mut asked = params.to_vec();
            asked.push(("limit", PAGE));
            if !cursor.is_empty() {
                asked.push(("cursor", &cursor));
            }
            let body = self.call(method, &asked)?;
            for item in body.get(key).items() {
                if let ControlFlow::Break(found) = look(item.clone()) {
                    return Ok(Some(found));
                }
            }
            let next = body.dig(&["response_metadata", "next_cursor"]);
            next.text().clone_into(&mut cursor);
            if cursor.is_empty() {
                return Ok(None);
            }
            if !read.insert(cursor.clone()) {
                return Err(Error::refused(format!(
                    "Slack {method} failed: its next page is one read before"
                )));
            }
        }
    }

    /// Every item of a list Slack pages.
    pub fn cursored(
        &mut self,
        method: &str,
        key: &str,
        params: &[(&str, &str)],
    ) -> Result<Vec<Json>, Error> {
        let mut found = Vec::new();
        self.each::<()>(method, key, params, |item| {
            found.push(item);
            ControlFlow::Continue(())
        })?;
        Ok(found)
    }

    /// The channels the bot can see, archived ones left out.
    pub fn channels(&mut self) -> Result<Vec<Json>, Error> {
        self.cursored(CHANNELS.0, CHANNELS.1, &CHANNELS.2)
    }

    /// A channel's ID, a name (#...) looked up once per client.
    pub fn channel_id(&mut self, channel: &str) -> Result<String, Error> {
        let Some(name) = channel.strip_prefix('#') else {
            return Ok(channel.to_owned());
        };
        if let Some(id) = self.channel_ids.get(channel) {
            return Ok(id.clone());
        }
        let (method, key, params) = CHANNELS;
        let found = self.each(method, key, &params, |item| {
            if item.get("name").as_str() == Some(name) {
                ControlFlow::Break(item.get("id").text().to_owned())
            } else {
                ControlFlow::Continue(())
            }
        })?;
        let id = found.ok_or_else(|| {
            Error::refused(format!(
                "Slack conversations.list: no channel {channel} the bot can see (invite it)"
            ))
        })?;
        self.channel_ids.insert(channel.to_owned(), id.clone());
        Ok(id)
    }

    /// Who the token's bot is, asked once per client.
    pub fn own(&mut self) -> Result<Own, Error> {
        if let Some(own) = &self.own {
            return Ok(own.clone());
        }
        let me = self.call("auth.test", &[])?;
        let mut own = Own {
            bot: me.get("bot_id").text().to_owned(),
            app: String::new(),
            user: me.get("user_id").text().to_owned(),
        };
        if !own.bot.is_empty() {
            let bot = self.call("bots.info", &[("bot", &own.bot)])?;
            let app = bot.dig(&["bot", "app_id"]);
            app.text().clone_into(&mut own.app);
        }
        self.own = Some(own.clone());
        Ok(own)
    }

    /// Every message in a channel (by its ID), newest first, with its marks; with a Unix time
    /// only those since.
    pub fn history(&mut self, channel: &str, oldest: Option<f64>) -> Result<Vec<Message>, Error> {
        let oldest = oldest.map(|oldest| format!("{oldest:.6}"));
        let mut params = vec![("channel", channel), ("include_all_metadata", "true")];
        params.extend(oldest.as_deref().map(|oldest| ("oldest", oldest)));
        let found = self.cursored("conversations.history", "messages", &params)?;
        Ok(found.into_iter().map(Message).collect())
    }

    /// The replies under a message, oldest first, with their marks.
    pub fn replies(&mut self, channel: &str, ts: &str) -> Result<Vec<Message>, Error> {
        let params = [
            ("channel", channel),
            ("ts", ts),
            ("include_all_metadata", "true"),
        ];
        let found = self.cursored("conversations.replies", "messages", &params)?;
        let found = found.into_iter().map(Message);
        Ok(found.filter(|message| message.ts() != ts).collect())
    }

    /// One message as Slack holds it, a reply where a thread other than itself is named; None
    /// when it is gone.
    pub fn message(
        &mut self,
        channel: &str,
        ts: &str,
        thread_ts: Option<&str>,
    ) -> Result<Option<Message>, Error> {
        let one = [
            ("channel", channel),
            ("limit", "1"),
            ("inclusive", "true"),
            ("include_all_metadata", "true"),
        ];
        let other = thread_ts.filter(|thread| !thread.is_empty() && *thread != ts);
        let body = if let Some(thread) = other {
            let mut params = vec![("ts", thread)];
            params.extend(one);
            params.push(("latest", ts));
            self.call("conversations.replies", &params)?
        } else {
            let mut params = vec![("latest", ts), ("oldest", ts)];
            params.extend(one);
            self.call("conversations.history", &params)?
        };
        let mut found = body.get("messages").items().iter();
        let found = found.find(|message| message.get("ts").as_str() == Some(ts));
        Ok(found.cloned().map(Message))
    }

    /// The times of the bot's own messages kept as a key, newest first; with `legacy`, those from
    /// before the marks it holds for too.
    pub fn find(
        &mut self,
        channel: &str,
        key: &str,
        legacy: Option<&dyn Fn(&Message) -> bool>,
        oldest: Option<f64>,
    ) -> Result<Vec<String>, Error> {
        let own = self.own()?;
        let history = self.history(channel, oldest)?;
        let found = history.iter().filter(|message| {
            let unmarked = message
                .payload_of(super::message::KEPT)
                .is_none_or(|payload| {
                    // A mark without a key tells as little as none.
                    *payload.get("key") == Json::Null
                });
            message.is_own(&own)
                && (message.key() == Some(key)
                    || (unmarked && legacy.is_some_and(|legacy| legacy(message))))
        });
        Ok(found.map(|message| message.ts().to_owned()).collect())
    }

    /// The bot's messages kept with something missing since a Unix time, oldest first. The message
    /// itself says so, so that whichever host posts next knows it too.
    pub fn lacking(&mut self, channel: &str, oldest: f64) -> Result<Vec<Lacking>, Error> {
        let own = self.own()?;
        let mut found = Vec::new();
        for message in self.history(channel, Some(oldest))? {
            let Some(key) = message.key().filter(|key| !key.is_empty()) else {
                continue;
            };
            let about = message.about();
            let lacks = about.get("lacks").map(Json::items).unwrap_or_default();
            if message.is_own(&own) && !lacks.is_empty() {
                found.push(Lacking {
                    key: key.to_owned(),
                    lacks: lacks.iter().map(|name| name.text().to_owned()).collect(),
                    posted: message.time(),
                });
            }
        }
        found.sort_by(|a, b| a.posted.total_cmp(&b.posted));
        Ok(found)
    }

    /// Deletes a message; one already gone is no error.
    pub fn delete(&mut self, channel: &str, ts: &str) -> Result<(), Error> {
        match self.call("chat.delete", &[("channel", channel), ("ts", ts)]) {
            Err(error) if !error.is_gone() => Err(error),
            _ => Ok(()),
        }
    }

    /// Deletes a message and first the bot's replies under it (Slack keeps the thread of a deleted
    /// one), all of them or only its pages: the records then stay under what shows as deleted.
    pub fn delete_thread(&mut self, channel: &str, ts: &str, under: Under) -> Result<(), Error> {
        let own = self.own()?;
        let replies = match self.replies(channel, ts) {
            Err(error) if error.is_gone() => return Ok(()),
            replies => replies?,
        };
        for reply in replies {
            if reply.is_own(&own) && (under == Under::All || reply.is_page()) {
                self.delete(channel, reply.ts())?;
            }
        }
        self.delete(channel, ts)
    }

    fn pinned(
        &mut self,
        method: &str,
        channel: &str,
        ts: &str,
        done: &[&str],
    ) -> Result<(), Error> {
        match self.call(method, &[("channel", channel), ("timestamp", ts)]) {
            Err(error) if !error.says(done) => Err(error),
            _ => Ok(()),
        }
    }

    /// Pins a message; one already pinned is no error.
    pub fn pin(&mut self, channel: &str, ts: &str) -> Result<(), Error> {
        self.pinned("pins.add", channel, ts, &["already_pinned"])
    }

    /// Takes a pin off; one already off, or a message gone, is no error.
    pub fn unpin(&mut self, channel: &str, ts: &str) -> Result<(), Error> {
        let done = ["no_pin", "not_pinned", "message_not_found"];
        self.pinned("pins.remove", channel, ts, &done)
    }

    /// Pins a message as the one standing of its family (a key's first word) and takes the pins off
    /// the bot's others of it since a Unix time, so that a channel's pins show today's.
    pub fn pin_only(
        &mut self,
        channel: &str,
        ts: &str,
        family: &str,
        oldest: f64,
    ) -> Result<(), Error> {
        self.pin(channel, ts)?;
        let own = self.own()?;
        for message in self.history(channel, Some(oldest))? {
            let key = message.key().unwrap_or_default();
            let of_family = key.split(' ').next() == Some(family);
            if message.ts() != ts && message.is_pinned() && message.is_own(&own) && of_family {
                self.unpin(channel, message.ts())?;
            }
        }
        Ok(())
    }

    /// The one rule of what a channel's pins show: of each kind the bot's newest kept message since a
    /// Unix time is pinned, and no pin the bot set on another of it stays; a kind that is off has
    /// none. The kinds in the order they are to stand, the top one first.
    ///
    /// The newest by the day in its key, so a day drawn again later takes no pin. Read from the
    /// channel itself, so a pin somebody took off, a run that failed before it moved one and a
    /// message another host keeps all come right at the next call. What Slack refuses is said,
    /// stops no other pin and is no failure of the caller's.
    pub fn pin_newest(
        &mut self,
        channel: &str,
        kinds: &[PinKind<'_>],
        oldest: f64,
    ) -> Result<(), Error> {
        let read = self.own().and_then(|own| {
            let mut read = self.history(channel, Some(oldest))?;
            read.retain(|message| message.is_own(&own));
            Ok(read)
        });
        let Some(mine) = or_say(read, "the pins were not looked at")? else {
            return Ok(());
        };
        // Slack shows the latest pin on top.
        for kind in kinds.iter().rev() {
            let moved = self.pin_kind(channel, kind, &mine);
            or_say(moved, &format!("{}: its pin was not moved", kind.family))?;
        }
        Ok(())
    }

    fn pin_kind(
        &mut self,
        channel: &str,
        kind: &PinKind<'_>,
        mine: &[Message],
    ) -> Result<(), Error> {
        let of_kind = mine
            .iter()
            .filter(|message| message.family() == kind.family);
        let mut found: Vec<Message> = of_kind.cloned().collect();
        if found.is_empty() && kind.is_on {
            found.extend(self.adopted(channel, kind, mine)?);
        }
        found.sort_by(|a, b| b.key().cmp(&a.key()).then(b.time().total_cmp(&a.time())));
        let standing = usize::from(kind.is_on).min(found.len());
        let (stands, others) = found.split_at(standing);
        for message in stands.iter().filter(|message| !message.is_pinned()) {
            self.pin(channel, message.ts())?;
        }
        for message in others.iter().filter(|message| message.is_pinned()) {
            // A person's pin is never taken off. One that does not say whose it is is the bot's.
            let bot = self.own()?.user;
            if message.pinned_by().is_none_or(|who| who == bot) {
                self.unpin(channel, message.ts())?;
            }
        }
        Ok(())
    }

    /// The newest of the messages posted before their kind was kept, by their titles: it is given
    /// the kind's key with its day, what it says left as it is.
    fn adopted(
        &mut self,
        channel: &str,
        kind: &PinKind<'_>,
        mine: &[Message],
    ) -> Result<Option<Message>, Error> {
        let mut found: Option<&Message> = None;
        for message in mine {
            let is_newer = found.is_none_or(|found| message.time() > found.time());
            if is_newer && message.key().is_none() && message.is_titled(kind.titles) {
                found = Some(message);
            }
        }
        let Some(message) = found else {
            return Ok(None);
        };
        let day = time::day(time::local(truncate(message.time())));
        let mark = marked(&format!("{} {day}", kind.family), 0, &Map::new());
        let (ts, text, blocks) = (message.ts(), message.text(), message.blocks());
        self.update(channel, ts, text, blocks, Some(&mark), None)?;
        let mut kept = message.0.as_map().cloned().unwrap_or_default();
        kept.insert("metadata", mark);
        Ok(Some(Message(Json::Map(kept))))
    }

    /// Replies under a message, in order, each marked a record with the key and its part: posted
    /// once, never edited or deleted after. Their times.
    pub fn append(
        &mut self,
        channel: &str,
        ts: &str,
        entry: &[Reply],
        key: &str,
    ) -> Result<Vec<String>, Error> {
        let mut posted = Vec::with_capacity(entry.len());
        for (part, reply) in (0_i64..).zip(entry) {
            let payload = Map::from_iter([("key", Json::from(key)), ("part", part.into())]);
            posted.push(self.post(&Post {
                channel,
                text: &reply.text,
                blocks: &reply.blocks,
                thread_ts: Some(ts),
                metadata: Some(mark(RECORD, payload)),
                attachments: &reply.attachments,
                ..Post::default()
            })?);
        }
        Ok(posted)
    }

    /// Edits a message, what it showed until now first appended to its thread with when it was
    /// replaced, so that the thread holds every earlier version. An edit that changes only whom it
    /// mentions records nothing. Each version is recorded once, by the key and the time it was
    /// written, also where an edit failed after it and is tried again.
    pub fn revise(&mut self, edit: &Revision<'_>) -> Result<(), Error> {
        let Revision {
            channel,
            ts,
            text,
            blocks,
            ..
        } = *edit;
        let before = self.message(channel, ts, edit.thread_ts)?;
        let parent = edit.thread_ts.filter(|ts| !ts.is_empty());
        if let Some(before) = before
            && said(before.text(), before.blocks()) != said(text, blocks)
        {
            let written = Some(before.edited_ts()).filter(|ts| !ts.is_empty());
            let version = format!("{} {}", edit.key, written.unwrap_or(before.ts()));
            let thread = if parent.is_some() || before.has_replies() {
                self.replies(channel, parent.unwrap_or(ts))?
            } else {
                Vec::new()
            };
            if !thread.iter().any(|r| r.recorded() == Some(&version)) {
                let when = time::minute(time::local(time::seconds_now()));
                let label = match self.language(channel)? {
                    Language::English => format!("_Earlier version, until {when}_"),
                    Language::Korean => format!("_{when}까지의 이전 내용_"),
                };
                let mut entry = copies(&label, &[&before]);
                if let Some(copy) = entry.get_mut(1) {
                    copy.attachments = before.attachments().to_vec();
                }
                self.append(channel, parent.unwrap_or(ts), &entry, &version)?;
            }
        }
        self.update(
            channel,
            ts,
            text,
            blocks,
            edit.metadata.as_ref(),
            edit.attachments,
        )?;
        Ok(())
    }

    /// The channel's role where its places are named by other IDs: each name looked up once.
    pub(super) fn role_by_id(&mut self, channel: &str) -> Result<Option<String>, Error> {
        if self.place_ids.is_empty() {
            let mut ids = BTreeMap::new();
            for (name, role) in self.places.clone() {
                match self.channel_id(&name) {
                    Ok(id) => _ = ids.insert(id, role),
                    Err(error) if error.is_stop() => return Err(error),
                    // A channel the bot does not see has no role; the others have theirs.
                    Err(_) => {}
                }
            }
            self.place_ids = ids;
        }
        Ok(self.place_ids.get(channel).cloned())
    }

    /// The mark of a message kept as a key, with nothing more said of it.
    pub(super) fn plain_mark(key: &str) -> Json {
        marked(key, 0, &Map::new())
    }
}

/// The list of the channels: its method, its key and what is asked of it.
const CHANNELS: (&str, &str, [(&str, &str); 2]) = (
    "conversations.list",
    "channels",
    [
        ("types", "public_channel,private_channel"),
        ("exclude_archived", "true"),
    ],
);

/// Which of the bot's replies go with a message.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Under {
    All,
    /// What is kept up to date, never a record.
    Pages,
}

/// An edit of a message that keeps what it said.
#[derive(Debug, Clone, Default)]
pub struct Revision<'a> {
    /// The channel's ID.
    pub channel: &'a str,
    pub ts: &'a str,
    pub text: &'a str,
    /// None of them: the text's own.
    pub blocks: &'a [Json],
    pub metadata: Option<Json>,
    pub key: &'a str,
    /// The thread, for an edit of a reply.
    pub thread_ts: Option<&'a str>,
    /// Each left as it is where None.
    pub attachments: Option<&'a [Json]>,
}
