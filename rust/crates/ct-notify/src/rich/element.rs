//! The elements of a rich text: spans with their styles, links and references.

use ct_text::Json;
use ct_text::json::{Map, object};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Mark {
    Bold,
    Italic,
    Code,
}

impl Mark {
    const ALL: [Mark; 3] = [Mark::Bold, Mark::Italic, Mark::Code];

    fn name(self) -> &'static str {
        match self {
            Mark::Bold => "bold",
            Mark::Italic => "italic",
            Mark::Code => "code",
        }
    }
}

/// The styles of a span, in the order they were put on it, as they are written.
#[derive(Debug, Clone, Default)]
pub(crate) struct Style(Vec<Mark>);

impl Style {
    pub(crate) fn of(mark: Mark) -> Self {
        Style(vec![mark])
    }

    pub(crate) fn has(&self, mark: Mark) -> bool {
        self.0.contains(&mark)
    }

    pub(crate) fn is_plain(&self) -> bool {
        self.0.is_empty()
    }
}

/// The same styles in any order.
impl PartialEq for Style {
    fn eq(&self, other: &Self) -> bool {
        Mark::ALL.iter().all(|&m| self.has(m) == other.has(m))
    }
}

#[derive(Debug, Clone, PartialEq)]
pub(crate) enum What {
    Text(String),
    /// A link with its text, "" where it shows its address.
    Link {
        url: String,
        text: String,
    },
    User(String),
    Group(String),
    /// here, channel or everyone.
    Broadcast(String),
    Channel(String),
    Emoji(String),
    /// A kind of Slack's this module neither writes nor shows.
    Other,
}

#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Element {
    pub(crate) what: What,
    pub(crate) style: Style,
}

impl Element {
    pub(crate) fn plain(what: What) -> Self {
        Element {
            what,
            style: Style::default(),
        }
    }

    pub(crate) fn text(text: impl Into<String>) -> Self {
        Element::plain(What::Text(text.into()))
    }

    /// The element with one more style; a reference or an emoji has none.
    pub(crate) fn styled(mut self, mark: Mark) -> Self {
        if matches!(self.what, What::Text(_) | What::Link { .. }) && !self.style.has(mark) {
            self.style.0.push(mark);
        }
        self
    }

    /// Whether it is a text that shows nothing.
    pub(crate) fn is_blank(&self) -> bool {
        matches!(&self.what, What::Text(text) if ct_text::text::strip(text).is_empty())
    }

    /// A reference or an emoji as Slack writes it; None for a text, a link and what is unknown.
    pub(crate) fn reference(&self) -> Option<String> {
        match &self.what {
            What::User(id) => Some(format!("<@{id}>")),
            What::Group(id) => Some(format!("<!subteam^{id}>")),
            What::Broadcast(range) => Some(format!("<!{range}>")),
            What::Channel(id) => Some(format!("<#{id}>")),
            What::Emoji(name) => Some(format!(":{name}:")),
            What::Text(_) | What::Link { .. } | What::Other => None,
        }
    }

    /// The element a block Slack holds has.
    fn read(node: &Json) -> Self {
        let own = |key: &str| node.get(key).text().to_owned();
        let what = match super::kind(node) {
            "text" => What::Text(own("text")),
            "link" => What::Link {
                url: own("url"),
                text: own("text"),
            },
            "user" => What::User(own("user_id")),
            "usergroup" => What::Group(own("usergroup_id")),
            "broadcast" => What::Broadcast(own("range")),
            "channel" => What::Channel(own("channel_id")),
            "emoji" => What::Emoji(own("name")),
            _ => What::Other,
        };
        let style = node.get("style");
        let marks = Mark::ALL
            .into_iter()
            .filter(|mark| style.get(mark.name()).truthy());
        Element {
            what,
            style: Style(marks.collect()),
        }
    }

    pub(crate) fn read_all(nodes: &Json) -> Vec<Self> {
        nodes.items().iter().map(Element::read).collect()
    }

    pub(crate) fn to_json(&self) -> Json {
        let one = |kind: &str, key: &str, value: &str| {
            Map::from_iter([("type", Json::from(kind)), (key, value.into())])
        };
        let mut node = match &self.what {
            What::Text(text) => one("text", "text", text),
            What::Link { url, text } => {
                let mut link = one("link", "url", url);
                if !text.is_empty() {
                    link.insert("text", text.as_str().into());
                }
                link
            }
            What::User(id) => one("user", "user_id", id),
            What::Group(id) => one("usergroup", "usergroup_id", id),
            What::Broadcast(range) => one("broadcast", "range", range),
            What::Channel(id) => one("channel", "channel_id", id),
            What::Emoji(name) => one("emoji", "name", name),
            What::Other => Map::new(),
        };
        if !self.style.is_plain() {
            let marks = self.style.0.iter();
            let style = marks.map(|mark| (mark.name(), Json::Bool(true))).collect();
            node.insert("style", Json::Map(style));
        }
        Json::Map(node)
    }
}

pub(crate) fn list_json(elements: &[Element]) -> Json {
    Json::List(elements.iter().map(Element::to_json).collect())
}

/// A node of a type with its elements.
pub(crate) fn node(kind: &str, elements: Json) -> Json {
    object([("type", kind.into()), ("elements", elements)])
}
