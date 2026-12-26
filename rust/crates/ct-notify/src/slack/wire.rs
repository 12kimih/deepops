//! What goes to Slack, and that nothing goes that may not.

use std::time::Duration;

use ct_text::json;
use ct_text::text::{of_file, repr};
use ct_text::{Json, number};
use ct_web::{Answer, Client};

use super::Tells;
use super::error::Error;
use super::mention::mentions;
use crate::rich::Content;
use crate::rich::inline::is_code;
use crate::tables::{POST_PARAMS, POSTS, REACHES_NOBODY};

const API: &str = "https://slack.com/api/";
/// The longest wait a rate-limited call takes before its one retry, in seconds.
const RETRY_MAX: i64 = 60;

/// Whether a call may reach a person rather than a channel: every one that is not known not to.
/// A post or an edit reaches one unless its place is a channel and it mentions no person (a
/// mention rings for them wherever it stands); a canvas's access, where it is given to members
/// by ID; any other, unless it is one of [`REACHES_NOBODY`].
pub fn reaches_person(method: &str, params: &[(&str, &str)]) -> bool {
    if POSTS.contains(&method) {
        return post_reaches_person(params);
    }
    if method == "canvases.access.set" {
        return !value(params, "user_ids").is_empty();
    }
    !REACHES_NOBODY.contains(&method)
}

fn post_reaches_person(params: &[(&str, &str)]) -> bool {
    // Another parameter may make a name in the text a mention, or carry a text of its own.
    let known = |(name, _): &(&str, &str)| POST_PARAMS.contains(name);
    if !is_channel(value(params, "channel")) || !params.iter().all(known) {
        return true;
    }
    let part = |name| {
        let text = value(params, name);
        json::parse(if text.is_empty() { "[]" } else { text })
    };
    let (Ok(blocks), Ok(attachments)) = (part("blocks"), part("attachments")) else {
        return true;
    };
    let content = Content {
        text: value(params, "text").to_owned(),
        blocks: vec![blocks],
        attachments: vec![attachments],
    };
    mentions(&content).person
}

/// A place a channel's members read: its name or its ID. A member (U..., W...), a DM (D...) and
/// a person by @name are none.
fn is_channel(place: &str) -> bool {
    let named = |name: &str| !name.is_empty() && !name.contains('\n');
    place.strip_prefix(['C', 'G']).is_some_and(is_code)
        || place.strip_prefix('#').is_some_and(named)
}

/// The value of a parameter, "" where it is not given.
fn value<'a>(params: &[(&str, &'a str)], name: &str) -> &'a str {
    let found = params.iter().find(|(own, _)| *own == name);
    found.map_or("", |&(_, value)| value)
}

/// A call that may be sent. There is no other way to make one than [`Request::permitted`], and
/// nothing else is sent.
pub(super) struct Request<'a> {
    method: &'a str,
    params: &'a [(&'a str, &'a str)],
}

impl<'a> Request<'a> {
    /// The call, unless it would reach a person from a client that tells nobody.
    pub(super) fn permitted(
        tells: Tells,
        method: &'a str,
        params: &'a [(&'a str, &'a str)],
    ) -> Result<Self, Error> {
        let request = Request { method, params };
        if tells == Tells::Nobody && reaches_person(method, params) {
            return Err(Error::coded(
                format!("Slack {method} not sent: this cluster tells no one"),
                "tells_no_one",
            ));
        }
        Ok(request)
    }

    /// The value of a parameter, "" where it has none.
    pub(super) fn param(&self, name: &str) -> &'a str {
        value(self.params, name)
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

    /// Every way of the Web API's to put something before one person.
    const TO_A_PERSON: [(&str, &str); 19] = [
        ("conversations.invite", "C0123"),
        ("files.completeUploadExternal", "C0123"),
        ("reminders.add", ""),
        ("a.method.of.next.year", "C0123"),
        ("chat.postMessage", ""),
        ("conversations.open", ""),
        ("chat.postMessage", "D0123"),
        ("chat.postMessage", "U0123"),
        ("chat.postMessage", "W0123"),
        ("chat.postMessage", "@kim"),
        ("chat.update", "D0123"),
        ("chat.update", "@김"),
        ("chat.postEphemeral", "C0123"),
        ("chat.scheduleMessage", "C0123"),
        ("chat.meMessage", "C0123"),
        ("chat.startStream", "C0123"),
        ("views.open", ""),
        ("views.push", ""),
        ("views.publish", ""),
    ];

    #[test]
    fn no_request_to_a_person_can_be_made_where_nobody_is_told() {
        for (method, channel) in TO_A_PERSON {
            let params = [("text", "x"), ("channel", channel)];
            let refused = Request::permitted(Tells::Nobody, method, &params).err();
            let code = refused.as_ref().and_then(Error::code);
            assert_eq!(code, Some("tells_no_one"), "{method} {channel}");
            assert!(Request::permitted(Tells::People, method, &params).is_ok());
        }
    }

    #[test]
    fn a_mention_in_a_channel_reaches_the_person() {
        let blocks = r#"[{"type": "section", "text": {"type": "mrkdwn", "text": "<@U0123>"}}]"#;
        for more in [
            ("text", "for <@U0123>"),
            ("blocks", blocks),
            ("blocks", "no JSON"),
            ("link_names", "1"),
        ] {
            let params = [("channel", "C0123"), more];
            assert!(reaches_person("chat.postMessage", &params), "{more:?}");
        }
        assert!(reaches_person(
            "canvases.access.set",
            &[("user_ids", "[\"U1\"]")]
        ));
        assert!(!reaches_person(
            "canvases.access.set",
            &[("channel_ids", "[\"C1\"]")]
        ));
    }

    #[test]
    fn a_channel_is_reached_whoever_is_told() {
        for (method, channel) in [
            ("chat.postMessage", "C0123"),
            ("chat.postMessage", "#admin"),
            ("chat.update", "G0123"),
            ("chat.delete", "D0123"),
            ("conversations.history", "D0123"),
        ] {
            let params = [("channel", channel)];
            assert!(
                Request::permitted(Tells::Nobody, method, &params).is_ok(),
                "{method} {channel}"
            );
        }
    }
}
