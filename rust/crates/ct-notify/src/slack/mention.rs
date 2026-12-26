//! Who a message notifies: found in it, put into it, left out of it.

use std::collections::BTreeSet;

use ct_text::Json;
use ct_text::chars::is_word;
use ct_text::json::{Map, object};
use ct_text::text::strip;

use super::wire::as_said;
use crate::rich::inline::{identifier, is_code};
use crate::rich::{self, ATTACHMENT_TEXT, Content, MRKDWN, kind};

/// Whom a message mentions, each as Slack writes it between `<` and `>`: `@U...`,
/// `!subteam^S...`, `!here`.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Mentions(BTreeSet<String>);

/// Whom a message mentions: by an element, or written out in a text Slack reads. A value shown
/// literally mentions no one, whatever it spells.
pub fn mentions(content: &Content) -> Mentions {
    let mut found = Mentions::default();
    found.in_text(&content.text);
    let nodes = content.blocks.iter().chain(&content.attachments);
    nodes.for_each(|node| found.walk(node));
    found
}

impl Mentions {
    /// Those of a text alone.
    pub(super) fn of(text: &str) -> Self {
        let mut found = Mentions::default();
        found.in_text(text);
        found
    }

    pub fn person(&self) -> bool {
        self.0.iter().any(|one| one.starts_with('@'))
    }

    /// Whether a group is among them, or everyone.
    pub fn group(&self) -> bool {
        self.0.iter().any(|one| one.starts_with('!'))
    }

    pub(super) fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Those that others do not have.
    pub(super) fn beside<'a>(&'a self, others: &'a Mentions) -> Vec<&'a str> {
        self.0.difference(&others.0).map(String::as_str).collect()
    }

    fn walk(&mut self, node: &Json) {
        let map = match node {
            Json::List(items) => return items.iter().for_each(|item| self.walk(item)),
            Json::Map(map) => map,
            _ => return,
        };
        let typed = map.get("type").filter(|kind| **kind != Json::Null);
        let named = |lead: &str, key: &str| {
            let name = node.find(key).map(as_said).unwrap_or_default();
            Some(format!("{lead}{name}"))
        };
        self.0.extend(match kind(node) {
            "user" => named("@", "user_id"),
            "usergroup" => named("!subteam^", "usergroup_id"),
            "broadcast" => named("!", "range"),
            _ => None,
        });
        for (key, value) in map {
            // Slack reads mrkdwn, and the texts of an object without a type (an attachment, its
            // fields). A rich text element shows its text as it is.
            let is_read = match typed {
                None => key == "value" || ATTACHMENT_TEXT.contains(&key),
                Some(_) => key == "text" && kind(node) == MRKDWN,
            };
            match value {
                Json::Str(text) if is_read => self.in_text(text),
                value => self.walk(value),
            }
        }
    }

    fn in_text(&mut self, text: &str) {
        for (at, _) in text.match_indices('<') {
            let rest = text.get(at + 1..).unwrap_or_default();
            self.0.extend(written(rest).map(str::to_owned));
        }
    }
}

/// The mention a text starts with, its `<` before it.
fn written(text: &str) -> Option<&str> {
    const GROUP: &str = "!subteam^";
    let code = |from: usize| {
        let bytes = text.bytes().skip(from);
        from + bytes.take_while(|&b| is_code_byte(b)).count()
    };
    let end = if text.starts_with("@U") || text.starts_with("@W") {
        Some(code(2)).filter(|&end| end > 2)
    } else if text.starts_with(GROUP) {
        Some(code(GROUP.len()))
    } else {
        let words = ["!here", "!channel", "!everyone"].iter();
        let whole = |word: &&&str| {
            text.strip_prefix(**word)
                .is_some_and(|tail| !tail.starts_with(is_word))
        };
        words.clone().find(whole).map(|word| word.len())
    };
    text.get(..end?)
}

fn is_code_byte(b: u8) -> bool {
    b.is_ascii_uppercase() || b.is_ascii_digit()
}

/// A text and its blocks with a mention first (`<!subteam^S0123ABCD>`), so that Slack notifies
/// them: a message with blocks notifies whom its blocks mention, its text is only the fallback.
/// An empty mention leaves both as they are.
pub fn mentioning(who: &str, text: &str, blocks: &[Json]) -> (String, Vec<Json>) {
    if who.is_empty() {
        return (text.to_owned(), blocks.to_vec());
    }
    let mut led = Vec::new();
    if !blocks.is_empty() {
        led = rich::blocks(who);
        led.extend_from_slice(blocks);
    }
    (format!("{who} {text}"), led)
}

/// Blocks with a mention opening the last line of the last rich text, before a button or small
/// print, so that it reads as part of that sentence. Without rich text it leads the blocks.
pub fn mentioning_closing(who: &str, blocks: &[Json]) -> Vec<Json> {
    if who.is_empty() {
        return blocks.to_vec();
    }
    opened(who, blocks).unwrap_or_else(|| mentioning(who, "", blocks).1)
}

/// The blocks with the mention in the closing line; None where there is no such line.
fn opened(who: &str, blocks: &[Json]) -> Option<Vec<Json>> {
    let at = blocks.iter().rposition(|b| kind(b) == "rich_text")?;
    let block = blocks.get(at)?;
    let (section, above) = block.get("elements").items().split_last()?;
    if kind(section) != "rich_text_section" {
        return None;
    }
    let (mut line, tail) = parted(section.get("elements").items());
    let mention = rich::blocks(who);
    let mention = mention.first().map(|block| block.get("elements").items());
    let mention = mention.and_then(<[Json]>::first)?;
    line.extend_from_slice(mention.get("elements").items());
    line.push(object([("type", "text".into()), ("text", " ".into())]));
    line.extend(tail);
    let mut sections = above.to_vec();
    sections.push(with(section, "elements", Json::List(line)));
    let mut out = blocks.to_vec();
    if let Some(own) = out.get_mut(at) {
        *own = with(block, "elements", Json::List(sections));
    }
    Some(out)
}

/// Elements cut where their last line starts.
fn parted(elements: &[Json]) -> (Vec<Json>, Vec<Json>) {
    for (i, element) in elements.iter().enumerate().rev() {
        let text = element.get("text").text();
        let Some(cut) = text.rfind('\n').filter(|_| kind(element) == "text") else {
            continue;
        };
        let (upper, lower) = text.split_at(cut + 1);
        let mut head = elements.get(..i).unwrap_or_default().to_vec();
        head.push(with(element, "text", upper.into()));
        let mut tail = Vec::new();
        if !lower.is_empty() {
            tail.push(with(element, "text", lower.into()));
        }
        tail.extend_from_slice(elements.get(i + 1..).unwrap_or_default());
        return (head, tail);
    }
    (Vec::new(), elements.to_vec())
}

/// An object with one value put in.
fn with(own: &Json, key: &str, value: Json) -> Json {
    let mut map = own.as_map().cloned().unwrap_or_else(Map::new);
    map.insert(key, value);
    Json::Map(map)
}

/// The mention a text of [`mentioning`]'s starts with ("" for none) and the rest of it.
pub fn unmentioning(text: &str) -> (&str, &str) {
    leading(text).unwrap_or(("", text))
}

fn leading(text: &str) -> Option<(&str, &str)> {
    let end = text.find('>')?;
    let inside = text.get(..end)?.strip_prefix('<')?;
    let target = inside.split_once('|').map_or(inside, |(target, _)| target);
    let person = target
        .strip_prefix('@')
        .map(|id| identifier(id, &['U', 'W']).is_some());
    let group = target.strip_prefix("!subteam^").map(is_code);
    let everyone = target
        .strip_prefix('!')
        .map(|name| !name.is_empty() && name.bytes().all(|b| b.is_ascii_lowercase()));
    if !person.or(group).or(everyone)? {
        return None;
    }
    let (who, rest) = text.split_at(end + 1);
    match rest.strip_prefix(' ') {
        Some(said) => Some((who, said)),
        None => (rest.is_empty() || rest == "\n").then_some((who, rest)),
    }
}

fn is_mention(element: &Json) -> bool {
    matches!(kind(element), "broadcast" | "usergroup" | "user")
}

/// Whether a block is only a mention, as [`mentioning`] puts first.
fn is_only_mention(block: &Json) -> bool {
    let sections = block.get("elements").items().iter();
    let mut parts = sections
        .flat_map(|section| section.get("elements").items())
        .peekable();
    kind(block) == "rich_text" && parts.peek().is_some() && parts.all(is_mention)
}

/// Nodes of blocks without their mentions, each with the space that follows it.
fn unmentioned(nodes: &[Json]) -> Vec<Json> {
    let mut out = Vec::with_capacity(nodes.len());
    let mut after = false;
    for node in nodes {
        if is_mention(node) {
            after = true;
            continue;
        }
        let cut = node.get("text").text().strip_prefix(' ');
        let cut = cut.filter(|_| after && kind(node) == "text");
        after = false;
        match cut {
            Some("") => {}
            Some(text) => out.push(without(&with(node, "text", text.into()))),
            None => out.push(without(node)),
        }
    }
    out
}

fn without(node: &Json) -> Json {
    match node.find("elements") {
        Some(Json::List(elements)) => with(node, "elements", Json::List(unmentioned(elements))),
        _ => node.clone(),
    }
}

/// What a message says, whoever it mentions: its text and what its blocks show. Two versions that
/// say the same differ in whom they notify, or where the mention stands, only.
pub fn said(text: &str, blocks: &[Json]) -> (String, String) {
    let led = blocks.first().is_some_and(is_only_mention);
    let shown = blocks.get(usize::from(led)..).unwrap_or_default();
    let text = strip(unmentioning(text).1).to_owned();
    (text, rich::read(&unmentioned(shown)))
}

/// Whether two lists of blocks show the same. Slack stores a block with IDs and flags of its own
/// and splits rich text its own way, so what is read back never equals what was posted.
pub fn shows_alike(a: &[Json], b: &[Json]) -> bool {
    a.iter().map(kind).eq(b.iter().map(kind)) && rich::read(a) == rich::read(b)
}
