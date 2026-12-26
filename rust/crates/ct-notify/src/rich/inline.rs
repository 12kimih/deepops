//! One line of the Markdown, read into its elements.
//!
//! At each place the forms of the grammar are tried, and one that stands there whole is taken;
//! what is none of them, a form that is not closed among it, is text.

use ct_text::chars::{is_space, is_word};

use super::element::{Element, Mark, Style, What};

/// The characters a backslash keeps from being read.
const ESCAPED: &str = "\\*_`[]<>:";

/// What stands at the start of a text: its elements and its length in bytes.
type Found = (Vec<Element>, usize);

/// The rich text elements of one line.
pub(crate) fn elements(line: &str) -> Vec<Element> {
    let mut out: Vec<Element> = Vec::new();
    let (mut at, mut from) = (0, 0);
    let mut before = None;
    while let Some(rest) = line.get(at..).filter(|rest| !rest.is_empty()) {
        let first = rest.chars().next();
        let Some((found, length)) = form(rest, before) else {
            at += first.map_or(1, char::len_utf8);
            before = first;
            continue;
        };
        push(&mut out, &literal(line.get(from..at).unwrap_or_default()));
        for element in found {
            // A character kept from being read joins the text around it.
            match &element.what {
                What::Text(text) if element.style.is_plain() => push(&mut out, text),
                _ => out.push(element),
            }
        }
        before = rest.get(..length).and_then(|form| form.chars().next_back());
        at += length;
        from = at;
    }
    push(&mut out, &literal(line.get(from..).unwrap_or_default()));
    out
}

/// Adds a text, to the one before it where that has no style either.
fn push(out: &mut Vec<Element>, text: &str) {
    if text.is_empty() {
        return;
    }
    match out.last_mut() {
        Some(Element {
            what: What::Text(last),
            style,
        }) if style.is_plain() => last.push_str(text),
        _ => out.push(Element::text(text)),
    }
}

/// The text with Slack's three entities as the characters they stand for.
pub(crate) fn literal(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('&') {
        let (head, tail) = rest.split_at(at);
        out.push_str(head);
        let (character, length) = entity(tail).unwrap_or(('&', 1));
        out.push(character);
        rest = tail.get(length..).unwrap_or_default();
    }
    out.push_str(rest);
    out
}

/// The entity a text starts with, and its length.
fn entity(text: &str) -> Option<(char, usize)> {
    [("&lt;", '<'), ("&gt;", '>'), ("&amp;", '&')]
        .into_iter()
        .find(|(entity, _)| text.starts_with(entity))
        .map(|(entity, character)| (character, entity.len()))
}

/// Whether a text holds what reads as an entity.
pub(crate) fn has_entity(text: &str) -> bool {
    let at = |at: usize| text.get(at..).and_then(entity);
    text.match_indices('&').any(|(i, _)| at(i).is_some())
}

/// The text without the backslashes that keep a character from being read.
pub(crate) fn unescaped(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        match chars.peek() {
            Some(&next) if c == '\\' && ESCAPED.contains(next) => {
                out.push(next);
                chars.next();
            }
            _ => out.push(c),
        }
    }
    out
}

/// The form that stands at the start of a text, the character before it given.
fn form(rest: &str, before: Option<char>) -> Option<Found> {
    match rest.chars().next()? {
        '\\' => escape(rest),
        '*' => bold(rest),
        '`' => code(rest),
        '[' => named_link(rest),
        '<' => reference(rest),
        ':' => emoji(rest, before),
        '_' => italic(rest, before),
        _ => None,
    }
}

fn escape(rest: &str) -> Option<Found> {
    let character = rest.chars().nth(1).filter(|&c| ESCAPED.contains(c))?;
    Some((vec![Element::text(character)], 2))
}

fn styled(inner: &str, mark: Mark) -> Vec<Element> {
    let inner = elements(inner).into_iter();
    inner.map(|element| element.styled(mark)).collect()
}

fn bold(rest: &str) -> Option<Found> {
    let inner = rest.strip_prefix("**")?;
    // At least one character stands between the stars, a star itself or not.
    let first = inner.chars().next()?.len_utf8();
    let end = first + inner.get(first..)?.find("**")?;
    Some((styled(inner.get(..end)?, Mark::Bold), end + 4))
}

fn italic(rest: &str, before: Option<char>) -> Option<Found> {
    if before.is_some_and(is_word) {
        return None;
    }
    let inner = rest.strip_prefix('_')?;
    let end = inner.find('_').filter(|&end| end > 0)?;
    let inside = inner.get(..end)?;
    let after = inner.get(end + 1..)?.chars().next();
    if inside.starts_with(is_space) || inside.ends_with(is_space) || after.is_some_and(is_word) {
        return None;
    }
    Some((styled(inside, Mark::Italic), end + 2))
}

fn code(rest: &str) -> Option<Found> {
    let inner = rest.strip_prefix('`')?;
    let mut chars = inner.char_indices();
    let end = loop {
        match chars.next()? {
            // It takes the character after it, whatever that is.
            (_, '\\') => _ = chars.next()?,
            (at, '`') => break at,
            _ => {}
        }
    };
    let inside = inner.get(..end).filter(|inside| !inside.is_empty())?;
    let element = Element {
        what: What::Text(literal(&unescaped(inside))),
        style: Style::of(Mark::Code),
    };
    Some((vec![element], end + 2))
}

fn named_link(rest: &str) -> Option<Found> {
    let inner = rest.strip_prefix('[')?;
    let close = inner.find(']').filter(|&at| at > 0)?;
    let address = inner.get(close..)?.strip_prefix("](")?;
    let end = address.find(|c| c == ')' || is_space(c))?;
    let url = address.get(..end).filter(|url| !url.is_empty())?;
    if !address.get(end..)?.starts_with(')') {
        return None;
    }
    let link = What::Link {
        url: url.to_owned(),
        text: literal(inner.get(..close)?),
    };
    Some((vec![Element::plain(link)], close + end + 4))
}

/// A link or a mention between `<` and `>`, with the words after a `|` in it.
fn reference(rest: &str) -> Option<Found> {
    let inner = rest.strip_prefix('<')?;
    let end = inner.find('>')?;
    let inside = inner.get(..end)?;
    let (target, words) = match inside.split_once('|') {
        Some((target, words)) => (target, Some(words)),
        None => (inside, None),
    };
    let what = if let Some(id) = target.strip_prefix('@') {
        What::User(identifier(id, &['U', 'W'])?.to_owned())
    } else if let Some(id) = target.strip_prefix("!subteam^") {
        What::Group(Some(id).filter(|id| is_code(id))?.to_owned())
    } else if let Some(range) = target.strip_prefix('!') {
        if words.is_some() || !matches!(range, "here" | "channel" | "everyone") {
            return None;
        }
        What::Broadcast(range.to_owned())
    } else if let Some(id) = target.strip_prefix('#') {
        What::Channel(identifier(id, &['C'])?.to_owned())
    } else {
        let address = ["https://", "http://", "mailto:"]
            .iter()
            .find_map(|scheme| target.strip_prefix(scheme))?;
        if address.is_empty() || address.contains(is_space) || words == Some("") {
            return None;
        }
        What::Link {
            url: target.to_owned(),
            text: literal(words.unwrap_or_default()),
        }
    };
    Some((vec![Element::plain(what)], end + 2))
}

/// The text where it is an ID of Slack's: one of these letters, then capitals and digits.
pub(crate) fn identifier<'a>(text: &'a str, first: &[char]) -> Option<&'a str> {
    text.strip_prefix(first)
        .is_some_and(is_code)
        .then_some(text)
}

/// Whether a text is capitals and digits, and not empty.
pub(crate) fn is_code(text: &str) -> bool {
    !text.is_empty() && text.bytes().all(is_code_byte)
}

/// What the IDs of Slack's are written with after their first letter.
pub(crate) fn is_code_byte(b: u8) -> bool {
    b.is_ascii_uppercase() || b.is_ascii_digit()
}

pub(crate) fn in_emoji(c: char) -> bool {
    c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, '_' | '+' | '-')
}

/// The name of an emoji at the start of a text, up to the colon that ends it. At least one letter
/// is in it: a clock (1:30:15) has none.
pub(crate) fn emoji_name(text: &str) -> Option<&str> {
    let name = text.get(..text.find(|c| !in_emoji(c))?)?;
    let ends = text.get(name.len()..)?.starts_with(':');
    (ends && name.contains(|c: char| c.is_ascii_lowercase())).then_some(name)
}

fn emoji(rest: &str, before: Option<char>) -> Option<Found> {
    let joins = |c: char| c == ':' || is_word(c);
    if before.is_some_and(joins) {
        return None;
    }
    let name = emoji_name(rest.strip_prefix(':')?)?;
    let length = name.len() + 2;
    if rest.get(length..)?.starts_with(joins) {
        return None;
    }
    let emoji = Element::plain(What::Emoji(name.to_owned()));
    Some((vec![emoji], length))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bold_before_a_particle_is_bold() {
        assert_eq!(
            elements("**3개**의 잡"),
            [
                Element::text("3개").styled(Mark::Bold),
                Element::text("의 잡")
            ]
        );
    }

    #[test]
    fn a_form_left_open_is_text() {
        for text in ["**x", "`x", "[x](y", "<@U1", ":x", "_x", "**", "\\"] {
            assert_eq!(elements(text), [Element::text(text)], "{text}");
        }
    }
}
