//! A message in a channel: what it may say, how many there may be, and that it arrives once.

use ct_sys::output;
use ct_sys::time::{self, OtherDay};
use ct_text::Json;
use ct_text::i18n::Language;
use ct_text::json::{Map, Style, dumps};

use super::Slack;
use super::client::TRIES;
use super::error::Error;
use super::mention::mentions;
use super::message::Message;
use super::message::mark;
use crate::random::random;
use crate::rich::Content;
use crate::rich::inline::identifier;
use crate::tables::LANGUAGE;

/// The mark of a post that has none of its caller's, and the key of every post's own: what finds
/// one Slack gave no answer to.
const SENT: &str = "cluster_sent";
const SENT_KEY: &str = "sent";
/// How far before its sending the copy of a post is looked for: Slack's clock against this
/// host's, in seconds.
const SENT_SKEW: f64 = 120.0;
/// The mark of an administrators' action, and how far back (seconds) one is known by its key: it
/// is said once, never as a reminder, and one asked for anew has a new key.
const ACTION: &str = "cluster_action";
const ACTION_KNOWN: f64 = 60.0 * 86400.0;
/// The bot's top-level posts in one channel within an hour past which the rest are folded into the
/// thread of one message, so that even a tool gone wrong posts at most one more an hour. The
/// budget alert fires at the same count.
const POST_BUDGET: usize = 20;
const HOUR: f64 = 3600.0;

/// What a top-level post in a channel is; a reply needs none.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Class<'a> {
    /// A message kept up to date.
    Kept,
    /// An announcement in the announcement channel: besides an action the only post that may
    /// mention a group or everyone.
    Notice,
    /// A day log's message.
    Log,
    /// A scheduled report.
    Report,
    /// What the cluster does at a moment people were told of: one plain line.
    Event,
    /// What an administrator must act on, sent once per its key.
    Action(&'a str),
    /// The answer to a person's request.
    Answer,
    /// A deleted message posted back from the delete log.
    Restored,
}

/// The classes as an error lists them.
const CLASSES: &str = "kept, notice, log, report, event, action, answer, restored";

impl Class<'_> {
    fn name(self) -> &'static str {
        match self {
            Class::Kept => "kept",
            Class::Notice => "notice",
            Class::Log => "log",
            Class::Report => "report",
            Class::Event => "event",
            Class::Action(_) => "action",
            Class::Answer => "answer",
            Class::Restored => "restored",
        }
    }
}

/// A message for a channel.
#[derive(Debug, Clone, Default)]
pub struct Post<'a> {
    /// Its name (#...) or its ID.
    pub channel: &'a str,
    pub text: &'a str,
    /// None of them: the text's own.
    pub blocks: &'a [Json],
    pub thread_ts: Option<&'a str>,
    /// Slack's message metadata: what the message is, so that the bot finds it again.
    pub metadata: Option<Json>,
    pub class: Option<Class<'a>>,
    /// Slack's legacy attachments, for a copy of a message that had them.
    pub attachments: &'a [Json],
}

/// The blocks given, None for the text's own.
pub(super) fn given(blocks: &[Json]) -> Option<&[Json]> {
    Some(blocks).filter(|blocks| !blocks.is_empty())
}

impl Slack {
    /// Posts in a channel; the message's time. No post mentions a person, and only an action and
    /// an announcement a group. An action the bot posted before is not posted again: its time is
    /// given back.
    pub fn post(&mut self, post: &Post<'_>) -> Result<String, Error> {
        let channel = post.channel;
        let refused = |why: &str| Error::refused(format!("Slack chat.postMessage{why}"));
        if identifier(channel, &['U', 'W']).is_some() {
            return Err(refused(&format!(
                ": {channel} is a person; a message to a person is a dm()"
            )));
        }
        let thread = post.thread_ts.filter(|ts| !ts.is_empty());
        if thread.is_none() && post.class.is_none() {
            return Err(refused(&format!(
                " to {channel}: a top-level post says what it is ({CLASSES})"
            )));
        }
        let mut content = Content::new(post.text, given(post.blocks));
        content.attachments = post.attachments.to_vec();
        let mentioned = mentions(&content);
        if mentioned.person() {
            return Err(refused(&format!(
                " to {channel}: a person is told by DM, never mentioned in a channel"
            )));
        }
        if post.class == Some(Class::Notice) && self.role(channel) != "announce" {
            return Err(refused(&format!(
                " to {channel}: an announcement goes to the announce channel"
            )));
        }
        if mentioned.group() && !matches!(post.class, Some(Class::Action(_) | Class::Notice)) {
            return Err(refused(&format!(
                " to {channel}: only an administrators' action or an announcement mentions a group"
            )));
        }
        let mut metadata = post.metadata.clone();
        if let Some(Class::Action(key)) = post.class {
            if key.is_empty() || metadata.is_some() {
                return Err(refused(&format!(
                    " to {channel}: an action carries its key"
                )));
            }
            if let Some(earlier) = self.acted(channel, key)? {
                return Ok(earlier);
            }
            metadata = Some(mark(ACTION, Map::from_iter([("key", Json::from(key))])));
        }
        // A day log's message is one a day already.
        let folded = if thread.is_none() && post.class != Some(Class::Log) {
            self.fold(channel)?
        } else {
            None
        };
        let place = match (thread, &folded) {
            (Some(_), _) => "thread",
            (None, Some(_)) => "folded",
            (None, None) => "top",
        };
        let ts = self.send(channel, &content, thread.or(folded.as_deref()), metadata)?;
        self.count_post(channel, post.class.map_or("reply", Class::name), place);
        Ok(ts)
    }

    fn count_post(&mut self, channel: &str, class: &str, place: &str) {
        if self.counts.is_none() || self.dry_run {
            return;
        }
        let role = self.role(channel);
        if let Some(counts) = &self.counts {
            counts.posted(&role, class, place);
        }
    }

    /// The time of the bot's action of a key in a channel; None also when the history cannot be
    /// read: the action is posted rather than lost.
    fn acted(&mut self, channel: &str, key: &str) -> Result<Option<String>, Error> {
        if self.dry_run {
            return Ok(None);
        }
        let read = self.find_action(channel, key, time::now() - ACTION_KNOWN);
        read.or_else(|error| told(error, &format!("{channel}: earlier actions not read")))
    }

    fn find_action(
        &mut self,
        channel: &str,
        key: &str,
        since: f64,
    ) -> Result<Option<String>, Error> {
        let own = self.own()?;
        let id = self.channel_id(channel)?;
        let history = self.history(&id, Some(since))?;
        let found = history.iter().find(|message| {
            let payload = message.payload_of(ACTION);
            message.is_own(&own)
                && payload.is_some_and(|payload| payload.get("key").as_str() == Some(key))
        });
        Ok(found.map(|message| message.ts().to_owned()))
    }

    /// The language a channel is written in, by its role; English where that is not known.
    pub fn language(&mut self, channel: &str) -> Language {
        let role = self.role(channel);
        match LANGUAGE.iter().find(|(own, _)| *own == role) {
            Some((_, "ko")) => Language::Korean,
            _ => Language::English,
        }
    }

    /// A channel's role, "other" for one of none.
    pub(super) fn role(&mut self, channel: &str) -> String {
        let named = self.places.iter().find(|(name, _)| name == channel);
        if let Some((_, role)) = named {
            return role.clone();
        }
        let by_name = self.places.iter().any(|(name, _)| name.starts_with('#'));
        let found = if by_name && !channel.starts_with('#') {
            self.role_by_id(channel)
        } else {
            None
        };
        found.unwrap_or_else(|| "other".to_owned())
    }

    /// The time of this hour's fold in a channel where the bot's posts are past the budget,
    /// whichever host sent them, posted by this call when needed. None below it, and where the
    /// history cannot be read: the post goes on, and its count still shows.
    fn fold(&mut self, channel: &str) -> Result<Option<String>, Error> {
        if self.dry_run {
            return Ok(None);
        }
        let folded = self.fold_past_budget(channel, time::now());
        folded.or_else(|error| told(error, &format!("{channel}: posts not folded")))
    }

    fn fold_past_budget(&mut self, channel: &str, now: f64) -> Result<Option<String>, Error> {
        let id = self.channel_id(channel)?;
        let own = self.own()?;
        let mut recent = self.history(&id, Some(now - HOUR))?;
        recent.retain(|message| message.is_own(&own) && message.is_top());
        if recent.len() < POST_BUDGET {
            return Ok(None);
        }
        let now = ct_text::number::truncate(now);
        let at = time::local(now);
        let key = format!("fold {} {:02}", time::day(at), at.hour());
        if let Some(found) = recent.iter().find(|m| m.key() == Some(&key)) {
            return Ok(Some(found.ts().to_owned()));
        }
        let content = Content::new(&fold_text(self.language(channel), now), None);
        let ts = self.send(&id, &content, None, Some(Slack::plain_mark(&key)))?;
        self.count_post(channel, "fold", "top");
        Ok(Some(ts))
    }

    /// Posts a message as it is, its metadata with a mark of its own; its time. One Slack gave no
    /// answer to is sent again only when no message in its channel or thread carries the mark;
    /// when that cannot be read, the failure stands.
    pub(super) fn send(
        &mut self,
        channel: &str,
        content: &Content,
        thread_ts: Option<&str>,
        metadata: Option<Json>,
    ) -> Result<String, Error> {
        const METHOD: &str = "chat.postMessage";
        let own = own_mark()?;
        let metadata = dumps(&with_mark(metadata, &own), Style::default());
        let blocks = dumps(&Json::List(content.blocks.clone()), Style::default());
        let attachments = dumps(&Json::List(content.attachments.clone()), Style::default());
        let mut params = vec![
            ("channel", channel),
            ("text", &content.text),
            ("blocks", &blocks),
            ("unfurl_links", "false"),
            ("unfurl_media", "false"),
            ("metadata", &metadata),
        ];
        if !content.attachments.is_empty() {
            params.push(("attachments", &attachments));
        }
        params.extend(thread_ts.map(|ts| ("thread_ts", ts)));
        let began = time::now();
        let mut tries = 0;
        let ts = loop {
            let error = match self.call(METHOD, &params) {
                Ok(answer) => break answer.get("ts").text().to_owned(),
                Err(error @ Error::NoAnswer(_)) => error,
                Err(error) => return Err(error),
            };
            tries += 1;
            if self.dry_run || tries >= TRIES {
                return Err(error);
            }
            self.wait_after(METHOD, tries)?;
            match self.landed(channel, thread_ts, &own, began) {
                Ok(Some(ts)) => break ts,
                Ok(None) => {}
                Err(stop) if stop.is_stop() => return Err(stop),
                Err(unread) => {
                    output::say(&format!(
                        "slack: {channel}: a post with no answer not sent again: its copy not \
                         read: {unread}"
                    ));
                    return Err(error);
                }
            }
        };
        if ts.is_empty() {
            return Err(Error::refused(format!(
                "Slack {METHOD} to {channel}: answered ok without the message's ts"
            )));
        }
        Ok(ts)
    }

    /// The time of the message that carries a post's mark, posted since a Unix time.
    fn landed(
        &mut self,
        channel: &str,
        thread_ts: Option<&str>,
        own: &str,
        since: f64,
    ) -> Result<Option<String>, Error> {
        let id = self.channel_id(channel)?;
        let found = match thread_ts {
            Some(ts) => self.replies(&id, ts)?,
            None => self.history(&id, Some(since - SENT_SKEW))?,
        };
        let mut found = found.iter();
        let found = found.find(|m| m.payload().get(SENT_KEY).as_str() == Some(own));
        Ok(found.map(|message| message.ts().to_owned()))
    }

    /// Edits only the look of a message, given as Slack holds it: whom it mentions may stay, and one
    /// it did not mention is refused.
    pub fn update_look(
        &mut self,
        channel: &str,
        old: &Message,
        text: &str,
        blocks: &[Json],
        metadata: Option<&Json>,
        attachments: Option<&[Json]>,
    ) -> Result<Json, Error> {
        let mut now = Content::new(text, given(blocks));
        now.attachments = attachments.unwrap_or_default().to_vec();
        let before = Content {
            text: old.text().to_owned(),
            blocks: old.blocks().to_vec(),
            attachments: old.attachments().to_vec(),
        };
        let (now, before) = (mentions(&now), mentions(&before));
        let new = now.beside(&before).join(", ");
        if new.is_empty() {
            return self.update(channel, old.ts(), text, blocks, metadata, attachments);
        }
        let ts = old.ts();
        Err(Error::refused(format!(
            "Slack chat.update to {channel}: {ts} did not mention {new}"
        )))
    }

    /// Edits a message; its mark and its attachments are left as they are where None.
    pub fn update(
        &mut self,
        channel: &str,
        ts: &str,
        text: &str,
        blocks: &[Json],
        metadata: Option<&Json>,
        attachments: Option<&[Json]>,
    ) -> Result<Json, Error> {
        let content = Content::new(text, given(blocks));
        let blocks = dumps(&Json::List(content.blocks), Style::default());
        let metadata = metadata.map(|metadata| dumps(metadata, Style::default()));
        let attachments = attachments.map(|own| dumps(&Json::List(own.to_vec()), Style::default()));
        let mut params = vec![
            ("channel", channel),
            ("ts", ts),
            ("text", &content.text),
            ("blocks", &blocks),
        ];
        params.extend(metadata.as_deref().map(|metadata| ("metadata", metadata)));
        params.extend(attachments.as_deref().map(|own| ("attachments", own)));
        self.call("chat.update", &params)
    }
}

/// A read that failed, said, as nothing found; a stop goes on.
fn told<T>(error: Error, what: &str) -> Result<Option<T>, Error> {
    if error.is_stop() {
        return Err(error);
    }
    output::say(&format!("slack: {what}: {error}"));
    Ok(None)
}

/// The metadata of a post with its own mark in it.
fn with_mark(metadata: Option<Json>, own: &str) -> Json {
    let mut metadata = match metadata {
        Some(Json::Map(map)) if !map.is_empty() => map,
        _ => Map::from_iter([("event_type", Json::from(SENT))]),
    };
    let payload = metadata.get("event_payload").and_then(Json::as_map);
    let mut payload = payload.cloned().unwrap_or_default();
    payload.insert(SENT_KEY, own.into());
    metadata.insert("event_payload", Json::Map(payload));
    Json::Map(metadata)
}

/// A mark no other post has: a random UUID (version 4, variant 1 of RFC 9562), as 32 digits.
fn own_mark() -> Result<String, Error> {
    let version = (random()? & !(0xf << 76)) | (0x4 << 76);
    let whole = (version & !(0x3 << 62)) | (0x2 << 62);
    Ok(format!("{whole:032x}"))
}

/// What the fold says at a Unix time: until the hour ends the posts go in its thread.
pub fn fold_text(language: Language, now: i64) -> String {
    let next = time::local(now + 3600);
    let start = next.with().minute(0).second(0).build().unwrap_or(next);
    let until = time::moment(start, time::local(now), OtherDay::Date);
    match language {
        Language::English => format!(
            "More than {POST_BUDGET} messages within the hour: the rest until {until} are in this \
             thread."
        ),
        Language::Korean => {
            format!("최근 1시간 메시지 {POST_BUDGET}개 초과, {until}까지 이 스레드에 게시")
        }
    }
}
