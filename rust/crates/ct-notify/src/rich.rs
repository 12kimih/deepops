//! Every text the cluster says in Slack, written once in one small Markdown and shown as written.
//!
//! Slack's own mrkdwn styles `*bold*` only where the star touches a space or punctuation, so bold
//! before a Korean particle ("*3개*의") shows its stars. A message is therefore sent as rich text
//! blocks, each span with its style set, and nothing is left for Slack to parse:
//!
//! ```text
//! **bold**  _italic_  `code`  [text](https://...)  <https://...|text>
//! - item (two spaces more per level)   > quote   ``` fenced, shown as typed ```
//! <@U123> <!subteam^S123> <!here> <#C123> :emoji:   (Slack's own references)
//! ```
//!
//! A value put into a text (a name, a path, a reason Slurm gave) goes through
//! [`crate::slack::text::escape`], so it is shown as it is.
//!
//! A block is Slack's document, sent to it and read back with fields of Slack's own, which a copy
//! must keep. So a message's blocks are [`Json`]; what is drawn and read of them has types of its
//! own in here.

pub(crate) mod element;
pub(crate) mod inline;
mod layout;
mod problems;
mod quiet;
mod shown;

use ct_text::Json;
use ct_text::json::{Map, object};

pub use layout::{RichText, blocks};
pub use problems::{of_blocks as problems, of_message as message_problems};
pub use quiet::{attachments as quiet_attachments, blocks as quiet, text as quiet_text};
pub use shown::{Mrkdwn, markdown, mrkdwn, plain, read};

/// The text object Slack reads as mrkdwn, mentions written out included.
pub(crate) const MRKDWN: &str = "mrkdwn";
/// The fields of a legacy attachment (Alertmanager's) that show text.
pub(crate) const ATTACHMENT_TEXT: [&str; 5] = ["pretext", "title", "text", "fallback", "footer"];

/// What a message is sent as.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Content {
    /// The text of its notification, where only a real reference mentions anyone.
    pub text: String,
    pub blocks: Vec<Json>,
    /// Slack's legacy attachments: only a copy of a message that had them carries any.
    pub attachments: Vec<Json>,
}

impl Content {
    /// The one place every posted and edited message passes: the text's own blocks where none
    /// are given, else those, their dividers laid out.
    pub fn new(text: &str, given: Option<&[Json]>) -> Self {
        let fallback = shown::fallback(text);
        Content {
            text: if fallback.is_empty() {
                " ".to_owned()
            } else {
                fallback
            },
            blocks: given.map_or_else(|| blocks(text), dividers),
            attachments: Vec::new(),
        }
    }
}

/// The type a block or an element says it is.
pub(crate) fn kind(node: &Json) -> &str {
    node.get("type").text()
}

/// An object of Slack's with one value put in, its other fields as they were.
pub(crate) fn with(own: &Json, key: &str, value: Json) -> Json {
    let mut map = own.as_map().cloned().unwrap_or_else(Map::new);
    map.insert(key, value);
    Json::Map(map)
}

/// The blocks with each divider kept only where it parts two parts: none first, last, under a
/// header (a title already parts the message from what is above) or after another. A part puts a
/// divider above itself without knowing what is there; this is where that is decided.
pub fn dividers(blocks: &[Json]) -> Vec<Json> {
    let mut out: Vec<Json> = Vec::with_capacity(blocks.len());
    for block in blocks {
        let above = out.last().map(kind);
        if kind(block) == "divider" && matches!(above, None | Some("divider" | "header")) {
            continue;
        }
        out.push(block.clone());
    }
    while out.last().map(kind) == Some("divider") {
        out.pop();
    }
    out
}

fn text_object(kind: &str, text: String) -> Json {
    object([("type", kind.into()), ("text", text.into())])
}

fn plain_text(text: &str) -> Json {
    object([
        ("type", "plain_text".into()),
        ("text", plain(text).into()),
        ("emoji", true.into()),
    ])
}

/// Small print, in mrkdwn as Slack takes no rich text there. A text mrkdwn cannot show as written
/// (a command right before a Korean particle, a value with a star) is rich text instead.
pub fn context<T: AsRef<str>>(texts: &[T]) -> Json {
    let texts: Vec<&str> = texts
        .iter()
        .map(AsRef::as_ref)
        .filter(|text| !text.is_empty())
        .collect();
    let shown: Vec<Mrkdwn> = texts.iter().map(|text| mrkdwn(text)).collect();
    if shown.iter().any(|shown| !shown.lost.is_empty()) {
        return section(&texts.join("\n"), None);
    }
    let elements = shown
        .into_iter()
        .map(|shown| text_object(MRKDWN, shown.text));
    object([
        ("type", "context".into()),
        ("elements", Json::List(elements.collect())),
    ])
}

/// A part's title, shown large; plain text, as Slack takes it. One past Slack's 150 characters is
/// refused by Slack, never cut here, so a check names it.
pub fn header(text: &str) -> Json {
    object([("type", "header".into()), ("text", plain_text(text))])
}

/// Up to ten texts side by side; Slack's fields take no rich text.
pub fn fields<T: AsRef<str>>(texts: &[T]) -> Json {
    let fields = texts
        .iter()
        .map(|text| text_object(MRKDWN, mrkdwn(text.as_ref()).text));
    object([
        ("type", "section".into()),
        ("fields", Json::List(fields.collect())),
    ])
}

/// One block of a short text. Beside an accessory (a button) Slack takes only mrkdwn, or plain
/// text where mrkdwn cannot show it as written; without one it is the rich text itself.
pub fn section(text: &str, accessory: Option<&Json>) -> Json {
    let Some(accessory) = accessory else {
        let text = if text.is_empty() { " " } else { text };
        return RichText::of(&text.split('\n').collect::<Vec<_>>()).to_json();
    };
    let shown = mrkdwn(text);
    let text = if shown.lost.is_empty() {
        text_object(MRKDWN, shown.text)
    } else {
        plain_text(text)
    };
    object([
        ("type", "section".into()),
        ("text", text),
        ("accessory", accessory.clone()),
    ])
}
