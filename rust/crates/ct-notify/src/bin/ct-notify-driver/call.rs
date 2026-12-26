//! A call: its arguments read as its function needs them, and why it has no answer.

use ct_notify::actions::Ledger;
use ct_notify::cards::BadLabel;
use ct_notify::rich::Content;
use ct_notify::slack::{Error, Page, Record, Reply, Slack};
use ct_sys::exits::{Failure, numbered};
use ct_text::Json;
use ct_text::json::Map;

/// Why a call has no answer.
pub(crate) enum No {
    Said(String),
    Slack(Error),
}

impl From<Error> for No {
    fn from(error: Error) -> Self {
        No::Slack(error)
    }
}

impl From<BadLabel> for No {
    fn from(error: BadLabel) -> Self {
        No::Said(error.to_string())
    }
}

impl From<ct_site::config::Error> for No {
    fn from(error: ct_site::config::Error) -> Self {
        No::Said(error.to_string())
    }
}

impl From<Failure> for No {
    fn from(failure: Failure) -> Self {
        No::Said(match &failure {
            Failure::File {
                path: Some(path),
                error,
            } => format!(
                "{}: {}",
                numbered(error),
                ct_text::text::repr(&path.to_string_lossy())
            ),
            other => other.to_string(),
        })
    }
}

pub(crate) type Answer = Result<Json, No>;

/// What the calls of one run share.
#[derive(Default)]
pub(crate) struct Held {
    pub(crate) client: Option<Slack>,
    pub(crate) cache: Map,
    pub(crate) record: Option<Record>,
    pub(crate) told: Map,
    pub(crate) missed: Map,
}

/// The arguments of a call, each read as its function needs it.
pub(crate) struct Call<'a>(pub(crate) &'a [Json]);

impl Call<'_> {
    pub(crate) fn at(&self, i: usize) -> &Json {
        self.0.get(i).unwrap_or(&Json::Null)
    }

    pub(crate) fn text(&self, i: usize) -> &str {
        self.at(i).text()
    }

    pub(crate) fn named(&self, i: usize) -> Option<&str> {
        self.at(i).as_str()
    }

    pub(crate) fn items(&self, i: usize) -> &[Json] {
        self.at(i).items()
    }

    pub(crate) fn on(&self, i: usize) -> bool {
        self.at(i).truthy()
    }

    pub(crate) fn size(&self, i: usize) -> usize {
        size(self.at(i))
    }

    pub(crate) fn time(&self, i: usize) -> Option<f64> {
        self.at(i).as_float()
    }

    pub(crate) fn texts(&self, i: usize) -> Vec<String> {
        self.items(i).iter().map(said).collect()
    }

    pub(crate) fn map(&self, i: usize) -> Map {
        self.at(i).as_map().cloned().unwrap_or_default()
    }
}

pub(crate) fn size(value: &Json) -> usize {
    value.as_int().and_then(|n| n.try_into().ok()).unwrap_or(0)
}

/// `str(value)`.
pub(crate) fn said(value: &Json) -> String {
    match value {
        Json::Str(text) => text.clone(),
        other => other.repr(),
    }
}

/// The items of a list, None for what is none: an empty one says something else.
pub(crate) fn listed(value: &Json) -> Option<&[Json]> {
    match value {
        Json::List(items) => Some(items),
        _ => None,
    }
}

pub(crate) fn list(items: Vec<Json>) -> Json {
    Json::List(items)
}

pub(crate) fn pair(text: String, blocks: Vec<Json>) -> Json {
    list(vec![text.into(), list(blocks)])
}

pub(crate) fn rows(value: &Json) -> Vec<Vec<String>> {
    let rows = value.items().iter();
    rows.map(|row| row.items().iter().map(said).collect())
        .collect()
}

pub(crate) fn events(value: &Json) -> Vec<(String, String)> {
    let one = |event: &Json| {
        let [rule, key] = [0, 1].map(|i| event.items().get(i).map(said).unwrap_or_default());
        (rule, key)
    };
    value.items().iter().map(one).collect()
}

pub(crate) fn content(value: &Json) -> Content {
    Content {
        text: value.get("text").text().to_owned(),
        blocks: value.get("blocks").items().to_vec(),
        attachments: value.get("attachments").items().to_vec(),
    }
}

pub(crate) fn pages(value: &Json) -> Vec<Page> {
    let page = |page: &Json| Page {
        text: page.items().first().map(said).unwrap_or_default(),
        blocks: page
            .items()
            .get(1)
            .map(Json::items)
            .unwrap_or_default()
            .to_vec(),
    };
    value.items().iter().map(page).collect()
}

/// A reply given as [text, blocks], [text, blocks, attachments] or [text, blocks, {origin, attachments}].
pub(crate) fn replies(value: &Json) -> Vec<Reply> {
    let reply = |(page, own): (Page, &Json)| {
        let more = own.items().get(2).unwrap_or(&Json::Null);
        let attachments = match more {
            Json::List(attachments) => attachments,
            other => other.get("attachments").items(),
        };
        Reply {
            text: page.text,
            blocks: page.blocks,
            attachments: attachments.to_vec(),
            origin: more.get("origin").as_map().cloned().unwrap_or_default(),
        }
    };
    pages(value)
        .into_iter()
        .zip(value.items())
        .map(reply)
        .collect()
}

pub(crate) fn written(replies: Vec<Reply>) -> Json {
    let one = |reply: Reply| pair(reply.text, reply.blocks);
    list(replies.into_iter().map(one).collect())
}

pub(crate) fn ledger(value: &Json) -> Ledger {
    let [path, textfile, days] = [0, 1, 2].map(|i| value.items().get(i).unwrap_or(&Json::Null));
    Ledger::new(path.text(), textfile.text(), days.as_int().unwrap_or(0))
}
