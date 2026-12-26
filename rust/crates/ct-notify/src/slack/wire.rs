//! What goes to Slack, and that nothing goes that may not.

use std::time::Duration;

use ct_text::json;
use ct_text::text::{of_file, repr};
use ct_text::{Json, number};
use ct_web::{Answer, Client};

use super::Tells;
use super::error::Error;
use super::mention::{Mentions, mentions};
use crate::rich::Content;
use crate::rich::inline::is_code;

const API: &str = "https://slack.com/api/";
/// The longest wait a rate-limited call takes before its one retry, in seconds.
const RETRY_MAX: i64 = 60;

/// The methods known to reach no person, of those the code calls: a read, or a change to a
/// channel, a message in one or an app's settings. One is added when code first calls it, once
/// its page of Slack's list says so (<https://docs.slack.dev/reference/methods>).
const REACHES_NOBODY: [&str; 24] = [
    "apps.connectManager",
    "apps.manifest.export",
    "apps.manifest.update",
    "auth.test",
    "bookmarks.add",
    "bookmarks.edit",
    "bookmarks.list",
    "bookmarks.remove",
    "bots.info",
    "canvases.delete",
    "canvases.edit",
    "chat.delete",
    "chat.getPermalink",
    "conversations.canvases.create",
    "conversations.history",
    "conversations.info",
    "conversations.list",
    "conversations.replies",
    "conversations.setPurpose",
    "conversations.setTopic",
    "pins.add",
    "pins.remove",
    "usergroups.list",
    "users.lookupByEmail",
];
/// What the client itself gives a post or an edit. Another parameter may make a name in the text
/// a mention, or carry a text of its own.
const POST_PARAMS: [&str; 9] = [
    "channel",
    "ts",
    "text",
    "blocks",
    "attachments",
    "metadata",
    "thread_ts",
    "unfurl_links",
    "unfurl_media",
];

/// Whether a call may reach a person rather than a channel: every one that is not known not to. A
/// post or an edit reaches one unless its place is a channel and it mentions nobody but the spared
/// (a group's mention rings, and everyone's, as a person's does); a canvas's access, where it is
/// given to members by ID.
pub fn reaches_person(method: &str, params: &[(&str, &str)], spared: &Mentions) -> bool {
    let request = Request { method, params };
    match method {
        "chat.postMessage" | "chat.update" => {
            !is_channel(request.param("channel"))
                || !params.iter().all(|(name, _)| POST_PARAMS.contains(name))
                || !(request.mentions()).is_some_and(|found| found.beside(spared).is_empty())
        }
        "canvases.access.set" => !request.param("user_ids").is_empty(),
        _ => !REACHES_NOBODY.contains(&method),
    }
}

/// A place a channel's members read: its name or its ID. A member (U..., W...), a DM (D...) and a
/// person by @name are none.
fn is_channel(place: &str) -> bool {
    let named = |name: &str| !name.is_empty() && !name.contains('\n');
    place.strip_prefix(['C', 'G']).is_some_and(is_code)
        || place.strip_prefix('#').is_some_and(named)
}

/// A call that may be sent. There is no other way to make one than [`Request::permitted`], and
/// nothing else is sent.
pub(super) struct Request<'a> {
    method: &'a str,
    params: &'a [(&'a str, &'a str)],
}

impl<'a> Request<'a> {
    /// The call, unless it would reach a person from a client that tells nobody, the spared aside.
    pub(super) fn permitted(
        tells: Tells,
        spared: &Mentions,
        method: &'a str,
        params: &'a [(&'a str, &'a str)],
    ) -> Result<Self, Error> {
        let request = Request { method, params };
        if tells == Tells::Nobody && reaches_person(method, params, spared) {
            return Err(Error::coded(
                format!("Slack {method} not sent: this cluster tells no one"),
                "tells_no_one",
            ));
        }
        Ok(request)
    }

    /// The value of a parameter, "" where it has none.
    pub(super) fn param(&self, name: &str) -> &'a str {
        let found = self.params.iter().find(|(own, _)| *own == name);
        found.map_or("", |&(_, value)| value)
    }

    /// Whom the message of a post mentions; None where it cannot be read.
    fn mentions(&self) -> Option<Mentions> {
        let list = |name: &str| match self.param(name) {
            "" => Some(Vec::new()),
            text => Some(match json::parse(text).ok()? {
                Json::List(items) => items,
                other => vec![other],
            }),
        };
        let content = Content {
            text: self.param("text").to_owned(),
            blocks: list("blocks")?,
            attachments: list("attachments")?,
        };
        Some(mentions(&content))
    }

    pub(super) fn has(&self, name: &str) -> bool {
        self.params.iter().any(|(own, _)| *own == name)
    }

    /// Slack's answer of any status, or why none came.
    pub(super) fn send(&self, token: &str, timeout: Duration) -> Result<Answer, String> {
        let pairs = self.params.iter();
        let body: Vec<String> = pairs
            .map(|(name, value)| format!("{}={}", quoted(name), quoted(value)))
            .collect();
        let bearer = format!("Bearer {token}");
        let headers = [
            ("Authorization", bearer.as_str()),
            ("Content-Type", "application/x-www-form-urlencoded"),
        ];
        let url = format!("{API}{}", self.method);
        Client::new(timeout)
            .post(&url, body.join("&").as_bytes(), &headers)
            .map_err(|error| error.as_raised())
    }

    /// Whether sending it twice does nothing twice: every read, and the writes whose second
    /// sending changes nothing. Never a post: Slack may have taken the first.
    pub(super) fn is_repeatable(&self) -> bool {
        const READS: [&str; 7] = [
            "list",
            "history",
            "replies",
            "info",
            "test",
            "lookupByEmail",
            "getPermalink",
        ];
        const WRITES: [&str; 6] = [
            "chat.update",
            "chat.delete",
            "pins.add",
            "pins.remove",
            "views.publish",
            "conversations.open",
        ];
        let lettered = |area: &str| {
            !area.is_empty() && area.bytes().all(|b| b.is_ascii_alphabetic() || b == b'.')
        };
        WRITES.contains(&self.method)
            || self
                .method
                .rsplit_once('.')
                .is_some_and(|(area, name)| lettered(area) && READS.contains(&name))
    }
}

/// `urllib.parse.quote_plus`.
fn quoted(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                out.push(char::from(byte));
            }
            b' ' => out.push('+'),
            _ => {
                let digit = |n: u8| char::from_digit(u32::from(n), 16).unwrap_or('0');
                out.push('%');
                out.push(digit(byte >> 4).to_ascii_uppercase());
                out.push(digit(byte & 0xf).to_ascii_uppercase());
            }
        }
    }
    out
}

/// The text of an answer, or Python's words on why it is none.
pub(crate) fn utf8(bytes: &[u8]) -> Result<String, String> {
    let read = String::from_utf8(bytes.to_vec());
    read.or_else(|error| of_file(error.into_bytes()))
        .map_err(|error| error.to_string())
}

/// The JSON of an answer, or why it has none.
pub(super) fn read(answer: &Answer) -> Result<Json, String> {
    let bytes = answer.body.as_slice();
    let bytes = bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes);
    json::parse(&utf8(bytes)?).map_err(|error| error.to_string())
}

/// An answer that is no success, as urllib words it.
pub(super) fn failed(answer: &Answer) -> String {
    format!("HTTP Error {}: {}", answer.status, answer.reason)
}

/// The seconds a 429 asks to wait; None where it names none, or more than [`RETRY_MAX`].
pub(super) fn retry_after(answer: &Answer) -> Option<Duration> {
    let named = answer.header("retry-after")?;
    let seconds = number::parse_int(named).filter(|n| (0..=RETRY_MAX).contains(n))?;
    u64::try_from(seconds).ok().map(Duration::from_secs)
}

/// `str(value)`: a text as it is, anything else as Python writes it.
pub(super) fn as_said(value: &Json) -> String {
    match value {
        Json::Str(text) => text.clone(),
        other => other.repr(),
    }
}

/// `repr` of the exception a JSON reader raises.
pub(super) fn raised(why: &str) -> String {
    format!("JSONDecodeError({})", repr(why))
}

#[cfg(test)]
mod tests {
    use super::*;

    const PERSON: &str =
        r#"[{"type": "rich_text", "elements": [{"type": "user", "user_id": "U1"}]}]"#;

    fn is_refused(method: &str, params: &[(&str, &str)]) -> bool {
        let admins = Mentions::of("<!subteam^S1>");
        assert!(Request::permitted(Tells::People, &Mentions::default(), method, params).is_ok());
        let refused = Request::permitted(Tells::Nobody, &admins, method, params).err();
        refused.as_ref().and_then(Error::code) == Some("tells_no_one")
    }

    #[test]
    fn a_method_nobody_has_judged_is_refused_where_nobody_is_told() {
        for method in [
            "conversations.open",
            "conversations.invite",
            "views.open",
            "views.publish",
            "views.push",
            "chat.postEphemeral",
            "chat.scheduleMessage",
            "chat.meMessage",
            "chat.startStream",
            "files.completeUploadExternal",
            "files.remote.share",
            "reminders.add",
            "reactions.add",
            "a.methodOfNextYear",
            "",
        ] {
            assert!(is_refused(method, &[("channel", "C0123")]), "{method}");
        }
        assert!(is_refused(
            "canvases.access.set",
            &[("user_ids", "[\"U1\"]")]
        ));
        assert!(!is_refused(
            "canvases.access.set",
            &[("channel_ids", "[\"C1\"]")]
        ));
        for method in REACHES_NOBODY {
            assert!(!is_refused(method, &[("channel", "D0123")]), "{method}");
        }
    }

    #[test]
    fn a_post_goes_to_a_channel_and_mentions_no_person() {
        for method in ["chat.postMessage", "chat.update"] {
            for place in [
                "D0123",
                "U0123",
                "W0123",
                "@kim",
                "@\u{ae40}",
                "kim",
                "",
                " C1",
                "C1\nD1",
            ] {
                assert!(
                    is_refused(method, &[("text", "x"), ("channel", place)]),
                    "{place}"
                );
            }
            for more in [
                ("text", "<@U0123> x"),
                ("text", "<!here> x"),
                ("text", "<!subteam^S1> <!subteam^S2>"),
                ("blocks", PERSON),
                ("attachments", r#"[{"text": "<@U0123>"}]"#),
                ("blocks", "[cut"),
                ("link_names", "true"),
                ("markdown_text", "x"),
            ] {
                assert!(
                    is_refused(method, &[("channel", "C0123"), more]),
                    "{more:?}"
                );
            }
            for place in ["C0123", "G0123", "#admin"] {
                let params = [("text", "<!subteam^S1> x"), ("channel", place)];
                assert!(!is_refused(method, &params), "{place}");
            }
        }
    }
}
