//! What a rich text shows, written out: as plain text, as Slack's mrkdwn, as it was typed.

use ct_text::Json;
use ct_text::chars::is_space;
use ct_text::text::{lstrip, rstrip, strip};

use super::element::{Element, Mark, What};
use super::layout::{Part, RichText, drawn};
use super::{inline, kind};

/// What a part's line begins with, and its elements; None for a code block, shown as typed.
fn led(part: &Part) -> Result<(String, &[Element]), &str> {
    match part {
        Part::Section(elements) => Ok((String::new(), elements)),
        Part::Quote(elements) => Ok(("> ".to_owned(), elements)),
        Part::Item { indent, elements } => Ok(("  ".repeat(*indent) + "- ", elements)),
        Part::Code(text) => Err(text),
    }
}

/// A link as text: its words with its address after them, or the address alone.
fn link(url: &str, text: &str) -> String {
    if text.is_empty() || text == url {
        url.to_owned()
    } else {
        format!("{text} ({url})")
    }
}

/// The element's text as a person reads it.
fn words(element: &Element) -> String {
    match &element.what {
        What::Text(text) => text.clone(),
        What::Link { url, text } => link(url, text),
        _ => element.reference().unwrap_or_default(),
    }
}

/// The characters Slack reads in a text as its entities.
fn entities(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

/// The lines of a text, each part's elements through one function and a code block's through another.
fn written(
    text: &str,
    line: impl Fn(&[Element]) -> String,
    code: impl Fn(&str) -> String,
) -> String {
    let blocks = drawn(text);
    let parts = blocks.iter().flat_map(|block| &block.0);
    let lines = parts.map(|part| match led(part) {
        Ok((lead, elements)) => lead + &line(elements),
        Err(typed) => code(typed),
    });
    lines.collect::<Vec<_>>().join("\n")
}

/// A code block's text: Slack takes no empty one.
fn typed(text: &str) -> &str {
    if text.is_empty() { " " } else { text }
}

/// A text of the Markdown as plain text, as a person reads it.
pub fn plain(text: &str) -> String {
    let line = |elements: &[Element]| elements.iter().map(words).collect();
    written(text, line, |code| typed(code).to_owned())
}

/// The same for the text Slack notifies with, which it reads: only a real reference mentions.
pub(crate) fn fallback(text: &str) -> String {
    let line = |elements: &[Element]| {
        let words = elements.iter().map(|element| {
            let reference = element.reference();
            reference.unwrap_or_else(|| entities(&words(element)))
        });
        words.collect()
    };
    written(text, line, |code| entities(typed(code)))
}

/// A text as Slack's mrkdwn.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Mrkdwn {
    pub text: String,
    /// What it cannot show as written, which stands in the text without its style.
    pub lost: Vec<String>,
}

/// A text of the Markdown as Slack mrkdwn, for the few places that take nothing else: a context,
/// a section's fields, a section beside a button.
pub fn mrkdwn(text: &str) -> Mrkdwn {
    let mut shown = Mrkdwn::default();
    let mut lines = Vec::new();
    for part in drawn(text).iter().flat_map(|block| &block.0) {
        lines.push(match led(part) {
            Ok((lead, elements)) => lead.replace("- ", "• ") + &marked(elements, &mut shown.lost),
            Err(code) => format!("```\n{}\n```", entities(typed(code))),
        });
    }
    shown.text = lines.join("\n");
    shown
}

/// Whether Slack shows a style whose marker has this character beside it, or none.
pub(super) fn is_edge(beside: Option<char>) -> bool {
    beside.is_none_or(|c| is_space(c) || c.is_ascii_punctuation())
}

/// Whether Slack would read a style in a text that has none: mrkdwn has no escape.
fn reads_as_style(text: &str) -> bool {
    let italic = |(at, _)| is_edge(text.get(..at).and_then(|head| head.chars().next_back()));
    text.contains(['*', '`', '~']) || text.match_indices('_').any(italic)
}

/// Elements as mrkdwn: a style's markers only where Slack shows them, elsewhere the text without
/// them, and that told.
fn marked(elements: &[Element], lost: &mut Vec<String>) -> String {
    let texts: Vec<(String, &'static str, bool)> = elements
        .iter()
        .map(|element| match &element.what {
            What::Link { url, text } if text.is_empty() => (format!("<{url}>"), "", true),
            What::Link { url, text } => (format!("<{url}|{}>", entities(text)), "", true),
            _ => {
                let marker = [(Mark::Code, "`"), (Mark::Bold, "*"), (Mark::Italic, "_")]
                    .into_iter()
                    .find(|(mark, _)| element.style.has(*mark))
                    .map_or("", |(_, marker)| marker);
                match element.reference() {
                    Some(reference) => (reference, marker, true),
                    None => (entities(&words(element)), marker, false),
                }
            }
        })
        .collect();
    let mut out = String::new();
    for (i, (text, marker, raw)) in texts.iter().enumerate() {
        let core = strip(text);
        let tail = text.get(rstrip(text).len()..).unwrap_or_default();
        let lead = text
            .get(..text.len() - lstrip(text).len())
            .unwrap_or_default();
        let next = || texts.get(i + 1).and_then(|(text, ..)| text.chars().next());
        let before = lead.chars().next_back().or_else(|| last(&out));
        let after = tail.chars().next().or_else(next);
        let styled = !marker.is_empty() && !core.is_empty();
        let safe = styled && is_edge(before) && is_edge(after);
        if (styled && !safe) || (!raw && reads_as_style(text)) {
            lost.push(core.to_owned());
        }
        if safe {
            out.extend([lead, marker, core, marker, tail]);
        } else {
            out.push_str(text);
        }
    }
    out
}

fn last(text: &str) -> Option<char> {
    text.chars().next_back()
}

/// What blocks show, a line for each part: code in backticks and code blocks in fences, a link as
/// "text (url)". It is what a message says, to compare and to print.
pub fn read(blocks: &[Json]) -> String {
    let mut out: Vec<String> = Vec::new();
    for block in blocks {
        match kind(block) {
            "rich_text" => out.extend(RichText::read(block).0.iter().map(|part| match led(part) {
                Ok((lead, elements)) => lead + &quoted(elements),
                Err(code) => format!("```\n{code}\n```"),
            })),
            "section" | "header" => {
                let text = block.get("text");
                if text.truthy() {
                    out.push(text.get("text").text().to_owned());
                }
                let fields = block.get("fields").items().iter();
                out.extend(fields.map(|field| field.get("text").text().to_owned()));
            }
            "context" => {
                let elements = block.get("elements").items().iter();
                out.extend(elements.map(|element| element.get("text").text().to_owned()));
            }
            _ => {}
        }
    }
    out.join("\n")
}

/// Elements as a test or a log quotes them.
fn quoted(elements: &[Element]) -> String {
    let one = |element: &Element| {
        let words = words(element);
        if element.style.has(Mark::Code) {
            format!("`{words}`")
        } else {
            words
        }
    };
    elements.iter().map(one).collect()
}

/// The Markdown a rich text block reads back as, so that a message the cluster posted can be
/// written again in the words it was written in.
pub fn markdown(block: &Json) -> String {
    let mut lines: Vec<String> = Vec::new();
    for part in &RichText::read(block).0 {
        match part {
            Part::Section(elements) => lines.push(typed_again(elements)),
            Part::Item { indent, elements } => {
                lines.push(format!(
                    "{}- {}",
                    "  ".repeat(*indent),
                    typed_again(elements)
                ));
            }
            Part::Code(text) => lines.push(format!("```\n{text}\n```")),
            Part::Quote(elements) => {
                let quote = typed_again(elements);
                lines.extend(quote.split('\n').map(|line| format!("> {line}")));
            }
        }
    }
    lines.join("\n")
}

fn typed_again(elements: &[Element]) -> String {
    let one = |element: &Element| match &element.what {
        What::Text(text) => {
            let style = &element.style;
            let mut piece = if style.has(Mark::Code) {
                format!("`{}`", text.replace('\\', "\\\\").replace('`', "\\`"))
            } else if style.has(Mark::Italic) {
                format!("_{}_", escaped(text))
            } else {
                escaped(text)
            };
            if style.has(Mark::Bold) {
                piece = format!("**{piece}**");
            }
            piece
        }
        What::Link { url, text } if text.is_empty() => format!("<{url}>"),
        What::Link { url, text } => format!("[{}]({url})", escaped(text)),
        _ => element.reference().unwrap_or_default(),
    };
    elements.iter().map(one).collect()
}

/// A text with a backslash before what would be read in it.
fn escaped(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for (at, c) in text.char_indices() {
        let emoji = || {
            let rest = text.get(at + 1..).unwrap_or_default();
            inline::emoji_name(rest).is_some()
        };
        if matches!(c, '\\' | '*' | '`' | '[' | '<' | '_') || (c == ':' && emoji()) {
            out.push('\\');
        }
        out.push(c);
    }
    if inline::has_entity(text) {
        out.replace('&', "&amp;")
    } else {
        out
    }
}
