//! A text of the Markdown laid out as rich text blocks within Slack's limits.

use std::mem::take;

use ct_text::Json;
use ct_text::json::object;
use ct_text::text::strip;

use super::element::{Element, What, list_json, node};
use super::inline;

/// The characters of source one block holds: Slack takes 3000 a section.
const MAX_CHUNK: usize = 2900;
/// What closing a fence and opening it again takes of them.
const FENCES: usize = 4;
const FENCE: &str = "```";

/// A part of a rich text block.
#[derive(Debug, Clone, PartialEq)]
pub(crate) enum Part {
    Section(Vec<Element>),
    Item {
        /// How deep the list is, from 0.
        indent: usize,
        elements: Vec<Element>,
    },
    /// Shown as typed.
    Code(String),
    Quote(Vec<Element>),
}

/// One rich text block.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct RichText(pub(crate) Vec<Part>);

impl RichText {
    /// The block of some lines of the Markdown.
    pub fn of(lines: &[&str]) -> Self {
        let mut drawing = Drawing::default();
        for line in lines {
            drawing.line(line);
        }
        drawing.done()
    }

    /// The block Slack holds, as far as its text goes.
    pub(crate) fn read(block: &Json) -> Self {
        let mut parts = Vec::new();
        for part in block.get("elements").items() {
            let elements = part.get("elements");
            match super::kind(part) {
                "rich_text_list" => {
                    let indent = part.get("indent").as_int();
                    let indent = indent.and_then(|n| n.try_into().ok()).unwrap_or(0);
                    parts.extend(elements.items().iter().map(|item| Part::Item {
                        indent,
                        elements: Element::read_all(item.get("elements")),
                    }));
                }
                // Slack may hold the text of one in several elements.
                "rich_text_preformatted" => parts.push(Part::Code(
                    elements
                        .items()
                        .iter()
                        .map(|element| element.get("text").text())
                        .collect(),
                )),
                "rich_text_quote" => parts.push(Part::Quote(Element::read_all(elements))),
                _ => parts.push(Part::Section(Element::read_all(elements))),
            }
        }
        RichText(parts)
    }

    pub fn to_json(&self) -> Json {
        let mut parts: Vec<Json> = Vec::new();
        let mut list: Option<(usize, Vec<Json>)> = None;
        for part in &self.0 {
            if let Part::Item { indent, elements } = part {
                let item = node("rich_text_section", list_json(elements));
                match &mut list {
                    // Items of one depth that follow each other are one list.
                    Some((depth, items)) if depth == indent => items.push(item),
                    _ => {
                        parts.extend(list.replace((*indent, vec![item])).map(list_node));
                    }
                }
                continue;
            }
            parts.extend(list.take().map(list_node));
            parts.push(match part {
                Part::Code(text) => {
                    let text = if text.is_empty() { " " } else { text };
                    node("rich_text_preformatted", list_json(&[Element::text(text)]))
                }
                Part::Quote(elements) => node("rich_text_quote", list_json(elements)),
                Part::Section(elements) | Part::Item { elements, .. } => {
                    node("rich_text_section", list_json(elements))
                }
            });
        }
        parts.extend(list.map(list_node));
        node("rich_text", Json::List(parts))
    }
}

fn list_node((indent, items): (usize, Vec<Json>)) -> Json {
    object([
        ("type", "rich_text_list".into()),
        ("style", "bullet".into()),
        ("indent", i64::try_from(indent).unwrap_or(i64::MAX).into()),
        ("elements", Json::List(items)),
    ])
}

/// A block while its lines are read.
#[derive(Default)]
struct Drawing<'t> {
    parts: Vec<Part>,
    paragraph: Vec<&'t str>,
    quote: Vec<&'t str>,
    /// The lines of a fence that is open.
    fence: Option<Vec<&'t str>>,
}

impl<'t> Drawing<'t> {
    fn line(&mut self, line: &'t str) {
        if let Some(fence) = &mut self.fence {
            if strip(line) == FENCE {
                let text = inline::literal(&inline::unescaped(&fence.join("\n")));
                self.parts.push(Part::Code(text));
                self.fence = None;
            } else {
                fence.push(line);
            }
            return;
        }
        if let Some(first) = line.strip_prefix(FENCE) {
            self.flush();
            let typed = Some(first).filter(|first| !strip(first).is_empty());
            self.fence = Some(typed.into_iter().collect());
        } else if let Some((indent, text)) = item(line) {
            self.flush();
            let mut elements = inline::elements(text);
            if elements.is_empty() {
                elements.push(Element::text(" "));
            }
            self.parts.push(Part::Item { indent, elements });
        } else if let Some(text) = line
            .strip_prefix("> ")
            .or_else(|| line.strip_prefix('>').filter(|rest| rest.is_empty()))
        {
            self.flush_paragraph();
            self.quote.push(text);
        } else {
            self.flush_quote();
            self.paragraph.push(line);
        }
    }

    fn flush(&mut self) {
        self.flush_paragraph();
        self.flush_quote();
    }

    fn flush_paragraph(&mut self) {
        if !self.paragraph.is_empty() {
            self.parts
                .push(Part::Section(lines(&take(&mut self.paragraph))));
        }
    }

    fn flush_quote(&mut self) {
        if !self.quote.is_empty() {
            self.parts.push(Part::Quote(lines(&take(&mut self.quote))));
        }
    }

    fn done(mut self) -> RichText {
        // A fence nobody closed is shown as typed.
        if let Some(fence) = self.fence.take() {
            self.paragraph.push(FENCE);
            self.paragraph.extend(fence);
        }
        self.flush();
        while let Some(Part::Section(elements)) = self.parts.last() {
            if !elements.iter().all(Element::is_blank) {
                break;
            }
            self.parts.pop();
        }
        RichText(self.parts)
    }
}

/// The depth and the text of a line that is a list's item.
fn item(line: &str) -> Option<(usize, &str)> {
    let rest = line.trim_start_matches(' ');
    let spaces = line.len() - rest.len();
    Some((spaces >> 1, rest.strip_prefix("- ")?))
}

/// The elements of several lines, a line break between them, texts of one style joined.
fn lines(lines: &[&str]) -> Vec<Element> {
    let mut out: Vec<Element> = Vec::new();
    let mut push = |element: Element| {
        if let What::Text(text) = &element.what
            && let Some(Element {
                what: What::Text(last),
                style,
            }) = out.last_mut()
            && *style == element.style
        {
            last.push_str(text);
        } else {
            out.push(element);
        }
    };
    for (i, line) in lines.iter().enumerate() {
        if i > 0 {
            push(Element::text("\n"));
        }
        inline::elements(line).into_iter().for_each(&mut push);
    }
    if out.is_empty() {
        out.push(Element::text(" "));
    }
    out
}

/// A text in pieces of at most [`MAX_CHUNK`] characters, cut at lines; a fence open at a cut is
/// closed in one piece and opened again in the next. Nothing is left out: a line that were could
/// be the mention that tells an owner.
fn chunks(text: &str) -> Vec<Vec<&str>> {
    let mut chunks = Vec::new();
    let mut chunk: Vec<&str> = Vec::new();
    let (mut size, mut fenced) = (0, false);
    for line in text.split('\n').flat_map(pieces) {
        let length = line.chars().count();
        // Each line but the first has a line break before it.
        if !chunk.is_empty() && size + chunk.len() + length + FENCES > MAX_CHUNK {
            let open: &[&str] = if fenced { &[FENCE] } else { &[] };
            chunk.extend(open);
            chunks.push(std::mem::replace(&mut chunk, open.to_vec()));
            size = open.len() * FENCE.len();
        }
        chunk.push(line);
        size += length;
        fenced ^= line.starts_with(FENCE);
    }
    chunks.push(chunk);
    chunks
}

/// A line in pieces a chunk can hold beside its fences.
fn pieces(line: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut rest = line;
    while let Some((at, _)) = rest.char_indices().nth(MAX_CHUNK - 2 * FENCES) {
        let (piece, tail) = rest.split_at(at);
        out.push(piece);
        rest = tail;
    }
    out.push(rest);
    out
}

/// A text of the Markdown as rich text blocks; none for an empty one.
pub fn blocks(text: &str) -> Vec<Json> {
    drawn(text).iter().map(RichText::to_json).collect()
}

/// The same before they are Slack's.
pub(crate) fn drawn(text: &str) -> Vec<RichText> {
    let blocks = chunks(text).into_iter().map(|lines| RichText::of(&lines));
    blocks.filter(|block| !block.0.is_empty()).collect()
}
