//! A copy of a message, for a log or an earlier version: who was named shows, and nobody is told.

use ct_text::Json;
use ct_text::json::{Map, object};

use super::{ATTACHMENT_TEXT, MRKDWN, kind};

/// Blocks as a copy shows them: each mention turned into its text, and no `block_id`, which Slack
/// gives each block and refuses twice in one message.
pub fn blocks(blocks: &[Json]) -> Vec<Json> {
    blocks.iter().map(node).collect()
}

fn node(own: &Json) -> Json {
    let map = match own {
        Json::List(items) => return Json::List(blocks(items)),
        Json::Map(map) => map,
        plain => return plain.clone(),
    };
    let named = match kind(own) {
        "user" => Some("user_id"),
        "usergroup" => Some("usergroup_id"),
        "broadcast" => Some("range"),
        _ => None,
    };
    if let Some(key) = named {
        let text = format!("@{}", own.get(key).text());
        return object([("type", "text".into()), ("text", text.into())]);
    }
    let is_read = kind(own) == MRKDWN;
    let quieted = map.iter().filter(|(key, _)| *key != "block_id");
    let quieted = quieted.map(|(key, value)| {
        let value = match value {
            Json::Str(words) if is_read && key == "text" => text(words).into(),
            value => node(value),
        };
        (key, value)
    });
    Json::Map(quieted.collect())
}

/// Slack's legacy attachments as a copy shows them.
pub fn attachments(attachments: &[Json]) -> Vec<Json> {
    let field = |field: &Json| match field.get("value") {
        Json::Str(value) => with(field, "value", text(value).into()),
        _ => field.clone(),
    };
    let one = |attachment: &Json| {
        let quieted = attachment.as_map().into_iter().flatten();
        let quieted = quieted.map(|(key, value)| {
            let value = match value {
                Json::Str(words) if ATTACHMENT_TEXT.contains(&key) => text(words).into(),
                Json::List(fields) if key == "fields" => {
                    Json::List(fields.iter().map(field).collect())
                }
                value => value.clone(),
            };
            (key, value)
        });
        Json::Map(quieted.collect())
    };
    attachments.iter().map(one).collect()
}

/// An object with one value put in.
fn with(own: &Json, key: &str, value: Json) -> Json {
    let mut map = own.as_map().cloned().unwrap_or_else(Map::new);
    map.insert(key, value);
    Json::Map(map)
}

/// A text Slack reads (a message's fallback, a section's) with every mention turned into its text.
pub fn text(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('<') {
        let (head, tail) = rest.split_at(at);
        out.push_str(head);
        if let Some((name, length)) = mention(tail) {
            out.push('@');
            out.push_str(name);
            rest = tail.get(length..).unwrap_or_default();
        } else {
            out.push('<');
            rest = tail.get(1..).unwrap_or_default();
        }
    }
    out.push_str(rest);
    out
}

/// The name in the mention a text starts with, and the mention's length.
fn mention(text: &str) -> Option<(&str, usize)> {
    let inner = text
        .strip_prefix("<@")
        .or_else(|| text.strip_prefix("<!"))?;
    let end = inner.find('>')?;
    let inside = inner.get(..end)?;
    let target = inside.split_once('|').map_or(inside, |(target, _)| target);
    let name = target.strip_prefix("subteam^").unwrap_or(target);
    let named = !name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric());
    named.then_some((name, end + 3))
}
