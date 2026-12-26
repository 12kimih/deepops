//! Alertmanager's v2 API, as far as its silences, its groups and its alerts go.

use std::fs;
use std::io::Read as _;
use std::time::Duration;

use ct_sys::exits::{Failure, numbered, reason};
use ct_sys::time;
use ct_text::json::{Map, Style, dumps};
use ct_text::text::strip;
use ct_text::{Json, json};
use ct_web::{Answer, Client};
use jiff::Timestamp;
use jiff::civil::DateTime;
use jiff::tz::{Offset, TimeZone};

use crate::base64::base64;
use crate::slack::wire::utf8;

const TIMEOUT: Duration = Duration::from_secs(30);
const SILENCES: &str = "/api/v2/silences";
/// The most of a refusal's own words that is said.
const SAID: usize = 200;

/// Alertmanager gave no usable answer; the text says why in one line.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub(crate) struct Error(pub(crate) String);

impl From<Error> for Failure {
    fn from(error: Error) -> Self {
        Failure::NoAnswer(error.0)
    }
}

/// How an Alertmanager is reached, by a tool's config.
#[derive(Debug, Clone, Default)]
pub(crate) struct Place {
    pub(crate) url: String,
    /// The file only root reads that holds USER:PASSWORD, "" for none.
    pub(crate) auth_file: String,
    /// The CA an https address is checked with, "" for the system's.
    pub(crate) ca_file: String,
}

impl Place {
    /// What a config names, by the keys each tool has for it.
    pub(crate) fn of(config: &Json) -> Self {
        let text = |key: &str| config.get(key).text().to_owned();
        Place {
            url: text("alertmanager_url"),
            auth_file: text("auth_file"),
            ca_file: text("ca_file"),
        }
    }
}

pub(crate) struct Alertmanager {
    url: String,
    client: Client,
    authorization: Option<String>,
}

enum Method<'a> {
    Get,
    Post(&'a Json),
    Delete,
}

impl Alertmanager {
    pub(crate) fn at(place: &Place) -> Result<Self, Error> {
        let signed = read_auth(&place.auth_file)?;
        let url = place.url.trim_end_matches('/').to_owned();
        let client = Client::new(TIMEOUT);
        let client = if place.ca_file.is_empty() {
            client
        } else {
            let failed = |why: &str| {
                let file = &place.ca_file;
                Error(format!("{file}: no CA to check {url} with: {why}"))
            };
            let pem = fs::read(&place.ca_file).map_err(|error| failed(&numbered(&error)))?;
            client
                .trusting(&pem)
                .ok_or_else(|| failed("no certificate in it"))?
        };
        Ok(Alertmanager {
            url,
            client,
            authorization: signed.map(|signed| format!("Basic {}", base64(signed.as_bytes()))),
        })
    }

    fn send(&self, method: &Method<'_>, path: &str) -> Result<Answer, ct_web::Error> {
        let url = format!("{}{path}", self.url);
        let mut headers = Vec::new();
        headers.extend(
            self.authorization
                .as_deref()
                .map(|own| ("Authorization", own)),
        );
        match method {
            Method::Get => self.client.get(&url, &[], &headers),
            Method::Delete => self.client.delete(&url, &headers),
            Method::Post(body) => {
                headers.push(("Content-Type", "application/json"));
                let body = dumps(body, Style::default());
                self.client.post(&url, body.as_bytes(), &headers)
            }
        }
    }

    fn call(&self, method: &Method<'_>, path: &str) -> Result<Json, Error> {
        let answer = self
            .send(method, path)
            .map_err(|error| Error(format!("{}: {error}", self.url)))?;
        let place = format!("{}{path}", self.url);
        if !answer.is_success() {
            let said = String::from_utf8_lossy(&answer.body);
            let said: String = strip(&said).chars().take(SAID).collect();
            let why = if said.is_empty() { answer.reason } else { said };
            return Err(Error(format!("{place}: HTTP {}: {why}", answer.status)));
        }
        if answer.body.trim_ascii().is_empty() {
            return Ok(Json::Null);
        }
        let unreadable = |why: String| Error(format!("{place}: unreadable JSON: {why}"));
        let text = utf8(&answer.body).map_err(unreadable)?;
        json::parse(&text).map_err(|error| unreadable(error.to_string()))
    }

    fn list(&self, path: &str, what: &str) -> Result<Vec<Json>, Error> {
        match self.call(&Method::Get, path)? {
            Json::List(items) => Ok(items),
            _ => Err(Error(format!("{}{path}: not a list of {what}", self.url))),
        }
    }

    pub(crate) fn silences(&self) -> Result<Vec<Json>, Error> {
        self.list(SILENCES, "silences")
    }

    /// The groups of alerts firing now, but for those acknowledged (a silence) or explained by
    /// another (an inhibition).
    pub(crate) fn groups(&self) -> Result<Vec<Json>, Error> {
        const OPEN: &str = "/api/v2/alerts/groups?active=true&silenced=false&inhibited=false";
        self.list(OPEN, "groups")
    }

    /// The names of every alert it holds, the acknowledged and the explained too.
    pub(crate) fn names(&self) -> Result<Vec<String>, Error> {
        let alerts = self.list("/api/v2/alerts", "alerts")?;
        let names = alerts
            .iter()
            .map(|alert| alert.dig(&["labels", "alertname"]));
        Ok(names
            .filter_map(|name| name.as_str().map(str::to_owned))
            .collect())
    }

    /// Makes a silence that starts now.
    pub(crate) fn create(&self, silence: &Map) -> Result<(), Error> {
        let mut body = silence.clone();
        body.insert("startsAt", rfc3339(time::seconds_now()).into());
        self.call(&Method::Post(&Json::Map(body)), SILENCES)?;
        Ok(())
    }

    pub(crate) fn expire(&self, id: &str) -> Result<(), Error> {
        self.call(&Method::Delete, &format!("/api/v2/silence/{id}"))?;
        Ok(())
    }
}

/// USER:PASSWORD, the first line of a file; None without one.
fn read_auth(path: &str) -> Result<Option<String>, Error> {
    if path.is_empty() {
        return Ok(None);
    }
    let mut text = String::new();
    fs::File::open(path)
        .and_then(|mut file| file.read_to_string(&mut text))
        .map_err(|error| Error(format!("{path}: {}", reason(&error))))?;
    let auth = strip(text.split(['\n', '\r']).next().unwrap_or_default());
    if !auth.contains(':') {
        return Err(Error(format!("{path}: not USER:PASSWORD")));
    }
    Ok(Some(auth.to_owned()))
}

/// A Unix time as Alertmanager takes one.
pub(crate) fn rfc3339(at: i64) -> String {
    let at = Offset::UTC.to_datetime(Timestamp::from_second(at).unwrap_or(Timestamp::UNIX_EPOCH));
    format!("{}Z", time::iso_second(at))
}

/// The Unix time of one as Alertmanager writes it (with Z or an offset, maybe fractions), its
/// fraction left out; None for what is none.
pub(crate) fn unix(text: &str) -> Option<i64> {
    let text = text.replace('Z', "+00:00");
    let (date, clock) = text.split_at_checked(10)?;
    let clock = clock.get(clock.chars().next()?.len_utf8()..)?;
    let (clock, offset) = clock.split_at(clock.find(['+', '-']).unwrap_or(clock.len()));
    let clock = clock.split_once('.').map_or(clock, |(whole, _)| whole);
    let at: DateTime = format!("{date}T{clock}").parse().ok()?;
    let zone = match offset {
        "" => TimeZone::system(),
        offset => {
            let (hours, minutes) = offset.get(1..)?.split_once(':')?;
            // No sum of theirs overflows, however long a number the server sends.
            let [hours, minutes] = [hours, minutes].map(|part| part.parse::<u8>().ok());
            let seconds = i32::from(hours?) * 3600 + i32::from(minutes?) * 60;
            let sign = if offset.starts_with('-') { -1 } else { 1 };
            TimeZone::fixed(Offset::from_seconds(sign * seconds).ok()?)
        }
    };
    Some(zone.to_timestamp(at).ok()?.as_second())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_time_of_any_form_is_the_same_second() {
        for text in [
            "2026-12-23T18:48:10Z",
            "2026-12-23T18:48:10.123456789Z",
            "2026-12-24T03:48:10+09:00",
            "2026-12-23T13:48:10.5-05:00",
        ] {
            assert_eq!(unix(text), Some(1_798_051_690), "{text}");
        }
        assert_eq!(rfc3339(1_798_051_690), "2026-12-23T18:48:10Z");
        for text in [
            "soon",
            "2026-12-23T18:48:10+999999:00",
            "2026-12-23T18:48:10+99:00",
            "2026-12-23T18:48:10+-5:00",
        ] {
            assert_eq!(unix(text), None, "{text}");
        }
    }
}
