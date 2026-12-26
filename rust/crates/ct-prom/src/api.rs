//! The one client for Prometheus' HTTP API. Every call is bounded, and every failure is one
//! line on why.

use std::fmt;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_text::json;
use ct_text::text::{lstrip, repr};
use ct_text::{Json, number};
use ct_web::Client;

/// Prometheus gave no usable answer.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub struct Error(pub String);

impl From<Error> for Failure {
    fn from(error: Error) -> Self {
        Failure::NoAnswer(error.0)
    }
}

/// One Prometheus, or another cluster's behind its web gateway.
pub struct Prometheus {
    url: String,
    token: String,
    client: Client,
}

/// Its token is no part of what a message or a log may show.
impl fmt::Debug for Prometheus {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Prometheus")
            .field("url", &self.url)
            .finish_non_exhaustive()
    }
}

/// The time a query is evaluated at.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum At {
    Now,
    /// A Unix time.
    Time(f64),
}

impl Prometheus {
    /// A client that waits so long for each step of an answer; `token`, when not "", goes with
    /// each request (another cluster's Prometheus behind its web gateway).
    pub fn new(url: &str, timeout: Duration, token: &str) -> Self {
        Prometheus {
            url: url.trim_end_matches('/').to_owned(),
            token: token.to_owned(),
            client: Client::new(timeout),
        }
    }

    /// The body of a GET, read whole.
    fn get(&self, path: &str, parameters: &[(&str, &str)]) -> Result<Vec<u8>, Error> {
        let bearer = format!("Bearer {}", self.token);
        let headers = [("Authorization", bearer.as_str())];
        let headers = if self.token.is_empty() {
            &[]
        } else {
            headers.as_slice()
        };
        let url = format!("{}{path}", self.url);
        let answer = self
            .client
            .get(&url, parameters, headers)
            .map_err(|error| Error(format!("{}: {error}", self.url)))?;
        if answer.is_success() {
            return Ok(answer.body);
        }
        // A refused query says why in its body.
        let said = json::parse(&String::from_utf8_lossy(&answer.body)).unwrap_or_default();
        let said = said.get("error").text();
        let why = if said.is_empty() {
            answer.reason.as_str()
        } else {
            said
        };
        Err(Error(format!("{url}: HTTP {}: {why}", answer.status)))
    }

    /// A read of the API, parsed; a string for an answer in plain text (/-/ready).
    pub fn read(&self, path: &str, parameters: &[(&str, &str)]) -> Result<Json, Error> {
        let body = self.get(path, parameters)?;
        let text = String::from_utf8_lossy(&body);
        if !lstrip(&text).starts_with('{') {
            return Ok(Json::Str(text.into_owned()));
        }
        json::parse(&text)
            .map_err(|error| Error(format!("{}{path}: unreadable JSON: {error}", self.url)))
    }

    /// The result list of an instant query, every label made safe to print: a label is what a
    /// host or a person named (a process, a folder), shown in terminals and messages.
    pub fn query(&self, expression: &str, at: At) -> Result<Vec<Json>, Error> {
        let time = match at {
            At::Now => None,
            At::Time(time) if time.fract() == 0.0 => Some(number::truncate(time).to_string()),
            At::Time(time) => Some(number::float_repr(time)),
        };
        let mut parameters = vec![("query", expression)];
        parameters.extend(time.as_deref().map(|time| ("time", time)));
        let reply = self.read("/api/v1/query", &parameters)?;
        if reply.get("status").text() != "success" {
            let why = match &reply {
                Json::Str(text) => text.chars().take(200).collect(),
                other => other
                    .get("error")
                    .as_str()
                    .map_or_else(|| other.get("error").repr(), str::to_owned),
            };
            return Err(Error(format!(
                "Prometheus query failed: {expression}: {why}"
            )));
        }
        match taken(reply, &["data", "result"]).printable() {
            Json::List(samples) => Ok(samples),
            other => Err(Error(format!(
                "Prometheus query failed: {expression}: a result of {}",
                repr(&other.repr())
            ))),
        }
    }
}

/// The value at the end of a path of keys, taken out; null where any is absent.
fn taken(reply: Json, path: &[&str]) -> Json {
    path.iter().fold(reply, |value, key| match value {
        Json::Map(mut map) => map.remove(key).unwrap_or_default(),
        _ => Json::Null,
    })
}

/// The value of a sample of an instant query; None for one without a number.
pub fn value(sample: &Json) -> Option<f64> {
    match sample.get("value").items().get(1)? {
        Json::Str(text) => number::parse_float(text),
        other => other.as_float(),
    }
}

/// The host a series came from: its host label, else its instance without the port.
pub fn host_of(metric: &Json) -> &str {
    let (host, instance) = (metric.get("host").text(), metric.get("instance").text());
    if host.is_empty() {
        instance.rsplit_once(':').map_or(instance, |(host, _)| host)
    } else {
        host
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_token_is_in_no_debug_text() {
        let gateway = Prometheus::new("https://metrics.example.org", Duration::ZERO, "s3cret");
        let shown = format!("{gateway:?}");
        assert!(
            shown.contains("example.org") && !shown.contains("s3cret"),
            "{shown}"
        );
    }
}
