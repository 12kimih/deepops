//! What a message would show that it should not: a marker nobody read. The tests and the docs'
//! notices are held to it.

use ct_text::Json;
use ct_text::chars::{is_space, is_word};
use ct_text::text::repr;

use super::shown::is_edge;
use super::{MRKDWN, inline, kind};

/// What a message of a text and its blocks would show raw, each "where: what".
pub fn of_message(text: &str, blocks: &Json, place: &str) -> Vec<String> {
    let mut out = Vec::new();
    if text.contains("**") {
        out.push(format!("{place} text: ** in the fallback: {}", repr(text)));
    }
    out.extend(of_blocks(blocks, place));
    out
}

/// The same of blocks, of one block, or of a view (Slack's "home" or "modal") with its blocks.
///
/// A rich text element that holds a marker went around the Markdown, or used some it does not
/// have. A style's marker in mrkdwn that touches a letter shows as itself.
pub fn of_blocks(node: &Json, place: &str) -> Vec<String> {
    let mut out = Vec::new();
    let view = matches!(kind(node), "home" | "modal") && node.find("blocks").is_some();
    let node = if view { node.get("blocks") } else { node };
    walk(node, place, false, &mut out);
    out
}

fn walk(node: &Json, path: &str, typed: bool, out: &mut Vec<String>) {
    let map = match node {
        Json::List(items) => {
            for (i, item) in items.iter().enumerate() {
                walk(item, &format!("{path}[{i}]"), typed, out);
            }
            return;
        }
        Json::Map(map) => map,
        _ => return,
    };
    match (kind(node), node.get("text")) {
        (MRKDWN, text) => {
            in_mrkdwn(text.text(), path, out);
            return;
        }
        ("text", Json::Str(text)) => {
            let code = node.dig(&["style", "code"]).truthy();
            if !typed && !code && is_raw(text) {
                out.push(format!("{path}: a marker in rich text: {}", repr(text)));
            }
            return;
        }
        _ => {}
    }
    let typed = typed || kind(node) == "rich_text_preformatted";
    for (key, value) in map {
        if matches!(key, "elements" | "blocks" | "fields" | "text" | "accessory") {
            walk(value, &format!("{path}.{key}"), typed, out);
        }
    }
}

/// Whether a shown text has a marker in it: a style, a link or a reference typed out, an entity,
/// an escape, or Markdown this grammar does not have (one star, `__`, `~~`, a heading, a table,
/// an item marked `*` or `+`).
fn is_raw(text: &str) -> bool {
    let at = |marker: &'static str| {
        let found = text.match_indices(marker);
        found.map(move |(at, _)| text.get(at + marker.len()..).unwrap_or_default())
    };
    let starts = ["http:", "https:", "mailto:", "@", "!", "#"];
    ["**", "`", "](", "~~"].iter().any(|m| text.contains(m))
        || at("<").any(|rest| starts.iter().any(|start| rest.starts_with(start)))
        || inline::has_entity(text)
        || at("\\").any(|rest| rest.starts_with(|c| "\\*_`[]<>:".contains(c)))
        || one_star(text)
        || underlined(text)
        || text.split('\n').any(is_foreign_line)
}

fn before(text: &str, at: usize) -> Option<char> {
    text.get(..at).and_then(|head| head.chars().next_back())
}

/// `*one star*`, no star beside either.
fn one_star(text: &str) -> bool {
    text.match_indices('*').any(|(at, _)| {
        let rest = text.get(at + 1..).unwrap_or_default();
        let Some(end) = rest.find(['*', '\n']).filter(|&end| end > 0) else {
            return false;
        };
        let (inside, tail) = rest.split_at(end);
        before(text, at) != Some('*')
            && !inside.starts_with(is_space)
            && !inside.ends_with(is_space)
            && tail.starts_with('*')
            && !tail.starts_with("**")
    })
}

/// `__two`, no letter before it.
fn underlined(text: &str) -> bool {
    // Pairs may share an underscore, so each place is looked at.
    text.match_indices('_').any(|(at, _)| {
        let rest = text.get(at + 1..).and_then(|rest| rest.strip_prefix('_'));
        rest.is_some_and(|rest| rest.starts_with(|c| !is_space(c)))
            && !before(text, at).is_some_and(is_word)
    })
}

/// A heading, a table's row or rule, or an item Slack draws none of.
fn is_foreign_line(line: &str) -> bool {
    let blank = |c| c == ' ' || c == '\t';
    let rest = line.trim_start_matches(blank);
    let heading = line.trim_start_matches('#');
    let item = rest
        .strip_prefix("* ")
        .or_else(|| rest.strip_prefix("+ "))
        .is_some_and(|text| text.starts_with(|c| !is_space(c)));
    let row = rest
        .strip_prefix('|')
        .is_some_and(|row| row.trim_end_matches(blank).ends_with('|'));
    let rule = line.match_indices('|').any(|(at, _)| {
        let cell = line.get(at + 1..).unwrap_or_default();
        let cell = cell.trim_start_matches(blank);
        cell.strip_prefix(':').unwrap_or(cell).starts_with("---")
    });
    ((1..=6).contains(&(line.len() - heading.len())) && heading.starts_with(' '))
        || item
        || row
        || rule
}

/// What a text in mrkdwn would show of its own markers.
fn in_mrkdwn(text: &str, place: &str, out: &mut Vec<String>) {
    let body = without_references(text);
    if body.contains("**") {
        out.push(format!("{place}: ** in mrkdwn: {}", repr(text)));
    }
    let mut at = 0;
    while let Some(rest) = body.get(at..).filter(|rest| !rest.is_empty()) {
        let first = rest.chars().next().unwrap_or_default();
        let Some(length) = span(rest, first) else {
            at += first.len_utf8();
            continue;
        };
        let (beside, whole) = (before(&body, at), rest.get(..length).unwrap_or_default());
        at += length;
        // An identifier's underscore (node_exporter) is no italic.
        if first == '_' && !is_edge(beside) {
            continue;
        }
        let after = body.get(at..).and_then(|rest| rest.chars().next());
        if !is_edge(beside) || !is_edge(after) {
            out.push(format!(
                "{place}: {} touches a letter, Slack shows the marks: {}",
                repr(whole),
                repr(text)
            ));
        }
    }
}

/// The length of the styled span a text starts with, its marker given.
fn span(text: &str, marker: char) -> Option<usize> {
    if !matches!(marker, '*' | '_' | '`') {
        return None;
    }
    let mut last = None;
    for (at, c) in text.char_indices().skip(1) {
        match last {
            None if is_space(c) => return None,
            Some(before) if c == marker && !is_space(before) => return Some(at + 1),
            _ if c == '\n' => return None,
            _ => last = Some(c),
        }
    }
    None
}

/// The text with a space in place of each link, reference and emoji, which Slack reads itself.
fn without_references(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(c) = rest.chars().next() {
        let length = reference(rest);
        if length > 0 {
            out.push(' ');
        } else {
            out.push(c);
        }
        let taken = length.max(c.len_utf8());
        rest = rest.get(taken..).unwrap_or_default();
    }
    out
}

/// The length of the reference a text starts with, 0 for none.
fn reference(text: &str) -> usize {
    let closed = |rest: &str, end: usize, close: char| {
        let ends = end > 0 && rest.get(end..).is_some_and(|tail| tail.starts_with(close));
        if ends { end + 2 } else { 0 }
    };
    if let Some(rest) = text.strip_prefix('<') {
        closed(rest, rest.find(['>', '\n']).unwrap_or(0), '>')
    } else if let Some(rest) = text.strip_prefix(':') {
        let end = rest.find(|c| !inline::in_emoji(c)).unwrap_or(0);
        closed(rest, end, ':')
    } else {
        0
    }
}
