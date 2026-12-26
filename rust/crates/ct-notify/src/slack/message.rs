//! A message as Slack holds it, and the marks the cluster's own carry.

use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::text::strip;

use crate::emoji::REPORT;

/// The mark of a message kept up to date, and of its pages.
pub(super) const KEPT: &str = "cluster_kept";
/// The mark of a record under a message, never edited or deleted once posted.
pub(super) const RECORD: &str = "cluster_record";

/// Who a token's bot is: what its own messages carry.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Own {
    pub bot: String,
    pub app: String,
    /// Its member ID: what Slack names as having changed what the bot did.
    pub user: String,
}

/// The mark of the message kept as a key; `part` is its reply's number, 0 the message itself.
/// What else the caller keeps about it goes in too, empty values left out.
pub fn marked(key: &str, part: i64, about: &Map) -> Json {
    let mut payload = Map::from_iter([("key", Json::from(key)), ("part", part.into())]);
    let about = about.iter().filter(|(_, value)| value.truthy());
    payload.extend(about.map(|(name, value)| (name, value.clone())));
    mark(KEPT, payload)
}

/// Slack's message metadata: what a message is, and what tells it from others of its kind.
pub(super) fn mark(event: &str, payload: Map) -> Json {
    object([
        ("event_type", event.into()),
        ("event_payload", Json::Map(payload)),
    ])
}

/// A message as Slack gives it: its fields as they are, those read here by name.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Message(pub Json);

impl Message {
    pub fn ts(&self) -> &str {
        self.0.get("ts").text()
    }

    /// When it was posted, as a Unix time.
    pub fn time(&self) -> f64 {
        seconds(self.ts())
    }

    pub fn text(&self) -> &str {
        self.0.get("text").text()
    }

    pub fn blocks(&self) -> &[Json] {
        self.0.get("blocks").items()
    }

    pub fn attachments(&self) -> &[Json] {
        self.0.get("attachments").items()
    }

    /// Whether it stands in the channel itself, not in a thread.
    pub fn is_top(&self) -> bool {
        match self.0.find("thread_ts") {
            None => true,
            Some(thread) => thread == self.0.get("ts"),
        }
    }

    pub fn has_replies(&self) -> bool {
        self.0.get("reply_count").truthy()
    }

    pub fn is_edited(&self) -> bool {
        self.0.get("edited").truthy()
    }

    pub fn is_pinned(&self) -> bool {
        self.0.get("pinned_to").truthy()
    }

    /// The time of its last edit, "" for one never edited.
    pub fn edited_ts(&self) -> &str {
        self.0.dig(&["edited", "ts"]).text()
    }

    /// Whether the bot posted it: the only messages its token may edit or delete. Another of the
    /// app's integrations posts with the app's ID but a bot's ID of its own.
    pub fn is_own(&self, own: &Own) -> bool {
        !own.bot.is_empty() && self.0.get("bot_id").as_str() == Some(&own.bot)
    }

    /// The kind of its mark, None for one without.
    pub fn event(&self) -> Option<&str> {
        self.0.dig(&["metadata", "event_type"]).as_str()
    }

    /// What its mark holds, where it is of a kind.
    pub fn payload_of(&self, event: &str) -> Option<&Json> {
        let payload = self.payload();
        (self.event() == Some(event)).then_some(payload)
    }

    pub(super) fn payload(&self) -> &Json {
        self.0.dig(&["metadata", "event_payload"])
    }

    /// Whether, as a reply, it is a page of what is kept up to date (or from before the marks),
    /// not a record.
    pub fn is_page(&self) -> bool {
        self.event().is_none_or(|event| event == KEPT)
    }

    /// The key of a message kept up to date; None for one of its pages, and for any other.
    pub fn key(&self) -> Option<&str> {
        let payload = self.payload_of(KEPT)?;
        let key = payload.get("key").as_str();
        key.filter(|_| !payload.get("part").truthy())
    }

    /// The kind of message kept up to date it is, its key's first word ("gpu-day 2026-12-07"'s
    /// gpu-day); "" for any other.
    pub fn family(&self) -> &str {
        let key = self.key().unwrap_or_default();
        key.split_once(' ').map_or(key, |(family, _)| family)
    }

    /// Whether its header names it one of these titles, a report's: its mark, the title, two
    /// spaces, when.
    pub(super) fn is_titled(&self, titles: &[String]) -> bool {
        let mut blocks = self.blocks().iter();
        let head = blocks.find(|block| block.get("type").as_str() == Some("header"));
        let said = head.map_or("", |head| head.dig(&["text", "text"]).text());
        let said = strip(said.strip_prefix(REPORT).unwrap_or(said));
        let names = |title: &String| {
            let when = said.strip_prefix(title.as_str());
            when.is_some_and(|when| when.starts_with("  "))
        };
        titles.iter().any(names)
    }

    /// Who set its pin, where Slack says so.
    pub(super) fn pinned_by(&self) -> Option<&str> {
        self.0.dig(&["pinned_info", "pinned_by"]).as_str()
    }

    /// The key of the record it is.
    pub fn recorded(&self) -> Option<&str> {
        self.payload_of(RECORD)?.get("key").as_str()
    }

    /// What was said about it when it was kept.
    pub fn about(&self) -> Map {
        let payload = self.payload_of(KEPT).and_then(Json::as_map);
        let about = payload.into_iter().flatten();
        about
            .filter(|(name, _)| !matches!(*name, "key" | "part"))
            .map(|(name, value)| (name, value.clone()))
            .collect()
    }
}

/// A time of Slack's as a number.
pub(crate) fn seconds(ts: &str) -> f64 {
    ct_text::number::parse_float(ts).unwrap_or(0.0)
}
