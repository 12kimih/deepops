//! One message kept up to date, with the pages of its full text in its thread.

use ct_sys::digest::{self, Algorithm};
use ct_sys::output;
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object};

use super::Slack;
use super::channel::Under;
use super::error::Error;
use super::message::{Message, Own, marked};
use super::post::{Class, Post};

/// A text with its blocks: a message, or one reply of its thread.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Page {
    pub text: String,
    pub blocks: Vec<Json>,
}

impl Page {
    /// What tells one version from another.
    fn digest(&self) -> String {
        let style = Style {
            unicode: true,
            sort_keys: true,
            ..Style::default()
        };
        let whole = Json::List(vec![
            self.text.as_str().into(),
            Json::List(self.blocks.clone()),
        ]);
        let mut digest = digest::hex(Algorithm::Sha256, dumps(&whole, style).as_bytes());
        digest.truncate(16);
        digest
    }
}

/// What [`Slack::keep`] knows of a message: the caller's to keep between runs.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Record {
    pub channel: String,
    pub ts: String,
    /// The times of its pages.
    pub replies: Vec<String>,
    /// The digests of what the message and its pages last showed.
    card: String,
    pages: Vec<String>,
}

impl Record {
    pub fn read(record: &Json) -> Self {
        let texts = |list: &Json| {
            let items = list.items().iter();
            items.map(|item| item.text().to_owned()).collect()
        };
        Record {
            channel: record.get("channel").text().to_owned(),
            ts: record.get("ts").text().to_owned(),
            replies: texts(record.get("replies")),
            card: record.dig(&["sums", "card"]).text().to_owned(),
            pages: texts(record.dig(&["sums", "replies"])),
        }
    }

    pub fn to_json(&self) -> Json {
        object([
            ("channel", self.channel.as_str().into()),
            ("ts", self.ts.as_str().into()),
            ("replies", self.replies.clone().into()),
            (
                "sums",
                object([
                    ("card", self.card.as_str().into()),
                    ("replies", self.pages.clone().into()),
                ]),
            ),
        ])
    }
}

/// A message to keep up to date.
pub struct Keep<'a> {
    /// Its name (#...) or its ID.
    pub channel: &'a str,
    pub key: &'a str,
    pub card: &'a Page,
    /// Its pages in order; None where its replies are not this call's.
    pub thread: Option<&'a [Page]>,
    pub record: Option<Record>,
    /// What tells a copy from before the marks.
    pub legacy: Option<&'a dyn Fn(&Message) -> bool>,
    /// Pin it when it is posted or taken over.
    pub pin: bool,
    /// What its own mark says of it.
    pub about: Map,
}

/// Where a message is and what of it is being kept.
struct Standing {
    record: Record,
    /// It was posted just now.
    fresh: bool,
    /// It was found in the channel, not by the record.
    taken: bool,
    /// The channel's history can be read.
    readable: bool,
}

impl Slack {
    /// Keeps one message in a channel under a key; the record of it. What the record says has not
    /// changed is not edited. The history is read on a first call of this client and whenever the
    /// record has no message, so no second copy ever stands: the recorded one is kept, else the
    /// newest, and the others are deleted. A message deleted by hand is posted again. Its pages
    /// are the only replies it edits or deletes.
    pub fn keep(&mut self, keep: &Keep<'_>) -> Result<Record, Error> {
        let mut at = Standing {
            record: keep.record.clone().unwrap_or_default(),
            fresh: false,
            taken: false,
            readable: true,
        };
        if at.record.channel.is_empty() {
            at.record.channel = self.channel_id(keep.channel)?;
        }
        let channel = at.record.channel.clone();
        let own = self.own()?;
        if !self.scanned.contains(keep.key) || at.record.ts.is_empty() {
            self.adopt(keep, &mut at)?;
        }
        let shown = keep.card.digest();
        if at.record.ts.is_empty() {
            self.post_card(keep, &mut at)?;
        } else {
            if at.taken {
                self.pin_kept(keep, &at.record)?;
            }
            if at.taken || at.record.card != shown {
                self.edit_card(keep, &mut at)?;
            }
        }
        let Some(thread) = keep.thread else {
            return Ok(Record {
                channel,
                ts: at.record.ts,
                card: shown,
                ..Record::default()
            });
        };
        let have = self.standing_pages(keep, &mut at, &own)?;
        // Digests say something of the replies that stand only while they are those recorded.
        let same = !at.fresh && !at.taken && have == at.record.replies;
        let known = if same {
            at.record.pages.as_slice()
        } else {
            &[]
        };
        let mut done = Record {
            channel,
            ts: at.record.ts,
            card: shown,
            ..Record::default()
        };
        for (i, page) in thread.iter().enumerate() {
            let digest = page.digest();
            let changed = known.get(i) != Some(&digest);
            let ts = self.keep_page(keep.key, &done, page, have.get(i), changed)?;
            done.replies.push(ts);
            done.pages.push(digest);
        }
        for ts in have.iter().skip(done.replies.len()) {
            self.delete(&done.channel, ts)?;
        }
        Ok(done)
    }

    /// Reads the channel for copies of the message and leaves one of them.
    fn adopt(&mut self, keep: &Keep<'_>, at: &mut Standing) -> Result<(), Error> {
        let key = keep.key;
        let channel = at.record.channel.clone();
        let found = match self.find(&channel, key, keep.legacy, None) {
            Err(error) if error.is_no_history() => {
                say(&format!(
                    "{key}: the channel's history is not readable ({error}); kept by its record \
                     alone. Import the app manifest and reinstall the app"
                ));
                at.readable = false;
                return Ok(());
            }
            found => found?,
        };
        let recorded = found.contains(&at.record.ts);
        let kept = if recorded {
            at.record.ts.clone()
        } else {
            found.first().cloned().unwrap_or_default()
        };
        for ts in found.iter().filter(|ts| **ts != kept) {
            self.delete_thread(&channel, ts, Under::Pages)?;
            say(&format!("{key}: deleted a second copy ({ts}), kept {kept}"));
        }
        if !recorded {
            if !kept.is_empty() {
                say(&format!(
                    "{key}: took over the message {kept} found in the channel"
                ));
                at.taken = true;
            }
            at.record = Record {
                channel,
                ts: kept,
                ..Record::default()
            };
        }
        self.scanned.insert(key.to_owned());
        Ok(())
    }

    fn mark_of(keep: &Keep<'_>) -> Json {
        marked(keep.key, 0, &keep.about)
    }

    fn post_card(&mut self, keep: &Keep<'_>, at: &mut Standing) -> Result<(), Error> {
        let ts = self.post(&Post {
            channel: &at.record.channel,
            text: &keep.card.text,
            blocks: &keep.card.blocks,
            metadata: Some(Slack::mark_of(keep)),
            class: Some(Class::Kept),
            ..Post::default()
        })?;
        at.record = Record {
            channel: at.record.channel.clone(),
            ts,
            ..Record::default()
        };
        at.fresh = true;
        self.pin_kept(keep, &at.record)
    }

    fn post_again(&mut self, keep: &Keep<'_>, at: &mut Standing, why: &str) -> Result<(), Error> {
        say(&format!(
            "{}: the message {} {why}; posting it again",
            keep.key, at.record.ts
        ));
        self.post_card(keep, at)
    }

    /// Pins the message where asked; one that cannot be stands unpinned.
    fn pin_kept(&mut self, keep: &Keep<'_>, record: &Record) -> Result<(), Error> {
        if !keep.pin {
            return Ok(());
        }
        match self.pin(&record.channel, &record.ts) {
            Err(error) if !error.is_stop() => {
                say(&format!("{}: not pinned: {error}", keep.key));
                Ok(())
            }
            pinned => pinned,
        }
    }

    fn edit_card(&mut self, keep: &Keep<'_>, at: &mut Standing) -> Result<(), Error> {
        let Page { text, blocks } = keep.card;
        let mark = Slack::mark_of(keep);
        let Record { channel, ts, .. } = &at.record;
        match self.update(channel, ts, text, blocks, Some(&mark), None) {
            Ok(_) => Ok(()),
            Err(error) if error.is_gone() => {
                self.delete_thread(channel, ts, Under::Pages)?;
                self.post_again(keep, at, &format!("could not be edited ({error})"))
            }
            Err(error) => Err(error),
        }
    }

    /// The times of the pages under the message, read where they can be.
    fn standing_pages(
        &mut self,
        keep: &Keep<'_>,
        at: &mut Standing,
        own: &Own,
    ) -> Result<Vec<String>, Error> {
        if at.fresh {
            return Ok(Vec::new());
        }
        let recorded = || {
            if at.taken {
                Vec::new()
            } else {
                at.record.replies.clone()
            }
        };
        if !at.readable {
            return Ok(recorded());
        }
        match self.replies(&at.record.channel, &at.record.ts) {
            Ok(replies) => {
                let pages = replies.iter().filter(|r| r.is_own(own) && r.is_page());
                Ok(pages.map(|reply| reply.ts().to_owned()).collect())
            }
            Err(error) if error.is_gone() => {
                self.post_again(keep, at, "is gone")?;
                Ok(Vec::new())
            }
            Err(error) if error.is_no_history() => Ok(recorded()),
            Err(error) => Err(error),
        }
    }

    /// One page where it belongs: the reply that stands there edited if it changed, else one posted.
    fn keep_page(
        &mut self,
        key: &str,
        kept: &Record,
        page: &Page,
        standing: Option<&String>,
        changed: bool,
    ) -> Result<String, Error> {
        let Page { text, blocks } = page;
        let number = i64::try_from(kept.replies.len()).unwrap_or(i64::MAX - 1) + 1;
        let mark = marked(key, number, &Map::new());
        if let Some(ts) = standing.filter(|ts| !ts.is_empty()) {
            if !changed {
                return Ok(ts.clone());
            }
            match self.update(&kept.channel, ts, text, blocks, Some(&mark), None) {
                Ok(_) => return Ok(ts.clone()),
                Err(error) if error.is_gone() => {}
                Err(error) => return Err(error),
            }
        }
        self.post(&Post {
            channel: &kept.channel,
            text,
            blocks,
            thread_ts: Some(&kept.ts),
            metadata: Some(mark),
            ..Post::default()
        })
    }
}

/// What was done beyond an edit.
fn say(line: &str) {
    output::say(&format!("slack: {line}"));
}
