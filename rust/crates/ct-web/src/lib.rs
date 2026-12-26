//! HTTP requests, each step of them bounded, with the host's certificates and proxies.
//!
//! The one crate that knows the HTTP library: its errors come out in the words Python's
//! urllib has for the same failure, which the programs print.

mod download;
pub mod tls;

pub use download::Download;

use std::env;
use std::fs;
use std::io::{self, Read as _};
use std::sync::{Arc, OnceLock};
use std::time::Duration;

use ct_sys::exits::numbered;
use ureq::tls::{Certificate, PemItem, RootCerts, TlsConfig, parse_pem};
use ureq::{Agent, Proxy, RequestBuilder, Timeout};

/// More than any answer of ours: past it something is wrong at the other end.
const LARGEST: u64 = 1 << 30;
/// The certificates a host trusts: the RHEL family's file, then the Debian family's.
const BUNDLES: [&str; 2] = [
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/certs/ca-certificates.crt",
];

/// What Python says of a connection that ended before the first line of an answer.
const NO_ANSWER: &str = "Remote end closed connection without response";

/// No answer came; its text says why in one line.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{why}")]
pub struct Error {
    why: String,
    /// Whether the request may have reached the other end.
    asked: bool,
}

impl Error {
    /// `str(error)` of what urllib raises: it wraps what kept a request from being sent, and
    /// leaves what came after as it was.
    pub fn as_raised(&self) -> String {
        if self.asked {
            self.why.clone()
        } else {
            format!("<urlopen error {}>", self.why)
        }
    }
}

/// An answer, whatever its status is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Answer {
    pub status: u16,
    /// The status in words.
    pub reason: String,
    pub body: Vec<u8>,
    headers: Vec<(String, String)>,
}

impl Answer {
    /// The first header of a name, given in lower case.
    pub fn header(&self, name: &str) -> Option<&str> {
        let mut headers = self.headers.iter();
        headers
            .find(|(own, _)| own == name)
            .map(|(_, value)| value.as_str())
    }

    pub fn is_success(&self) -> bool {
        (200..300).contains(&self.status)
    }
}

/// A client that waits so long for each step: the connection, each read, each write.
///
/// It reads the certificates the host trusts at its first request over HTTPS and keeps them, as
/// its copies do: a program that runs for long makes one a round, or it never meets a new CA.
#[derive(Debug, Clone)]
pub struct Client {
    timeout: Duration,
    /// The certificates trusted in place of the host's.
    authority: Option<RootCerts>,
    /// What asks over HTTP, and over HTTPS, each made at its first request.
    plain: Arc<OnceLock<Agent>>,
    private: Arc<OnceLock<Agent>>,
}

impl Client {
    pub fn new(timeout: Duration) -> Self {
        Client {
            timeout,
            authority: None,
            plain: Arc::default(),
            private: Arc::default(),
        }
    }

    /// The same client, its certificates with it, for one who has so long for each step.
    #[must_use]
    pub fn waiting(&self, timeout: Duration) -> Self {
        Client {
            timeout,
            ..self.clone()
        }
    }

    /// The same client, trusting for HTTPS the certificates of a PEM text alone; None where the
    /// text has none.
    pub fn trusting(self, pem: &[u8]) -> Option<Self> {
        let certificates = certificates(pem);
        (!certificates.is_empty()).then_some(Client {
            authority: Some(RootCerts::from(certificates.into_iter())),
            ..Client::new(self.timeout)
        })
    }

    pub fn get(
        &self,
        url: &str,
        parameters: &[(&str, &str)],
        headers: &[(&str, &str)],
    ) -> Result<Answer, Error> {
        let mut request = self.asking(url, self.agent(url).get(url));
        request = request.query_pairs(parameters.iter().copied());
        for (name, value) in headers {
            request = request.header(*name, *value);
        }
        answered(request.call(), secure(url))
    }

    pub fn delete(&self, url: &str, headers: &[(&str, &str)]) -> Result<Answer, Error> {
        let mut request = self.asking(url, self.agent(url).delete(url));
        for (name, value) in headers {
            request = request.header(*name, *value);
        }
        answered(request.call(), secure(url))
    }

    pub fn post(&self, url: &str, body: &[u8], headers: &[(&str, &str)]) -> Result<Answer, Error> {
        let mut request = self.asking(url, self.agent(url).post(url));
        for (name, value) in headers {
            request = request.header(*name, *value);
        }
        answered(request.send(body), secure(url))
    }

    /// What asks for an address. Each request has a connection of its own: one kept may be closed
    /// by the server as the next is sent on it, and a post is never sent twice.
    fn agent(&self, url: &str) -> &Agent {
        let config = || {
            Agent::config_builder()
                .http_status_as_error(false)
                .max_idle_connections(0)
                .user_agent("deepops")
        };
        if secure(url) {
            self.private.get_or_init(|| {
                let authority = safely(self.authority.clone());
                config().tls_config(authority).build().into()
            })
        } else {
            self.plain.get_or_init(|| config().build().into())
        }
    }

    /// A request with this client's time for each step, by the proxy of its address.
    fn asking<Any>(&self, url: &str, request: RequestBuilder<Any>) -> RequestBuilder<Any> {
        request
            .config()
            .timeout_connect(Some(self.timeout))
            .timeout_per_read(Some(self.timeout))
            .timeout_per_write(Some(self.timeout))
            .proxy(proxy(url))
            .build()
    }
}

/// How a connection is made safe: with these certificates trusted, or the host's.
fn safely(authority: Option<RootCerts>) -> TlsConfig {
    let provider = Arc::new(rustls::crypto::aws_lc_rs::default_provider());
    TlsConfig::builder()
        .unversioned_rustls_crypto_provider(provider)
        .root_certs(authority.unwrap_or_else(trusted))
        .build()
}

fn secure(url: &str) -> bool {
    url.starts_with("https:")
}

/// The certificates of a PEM text; one that cannot be read is one nobody trusts.
fn certificates(pem: &[u8]) -> Vec<Certificate<'static>> {
    let items = parse_pem(pem).filter_map(|item| match item {
        Ok(PemItem::Certificate(certificate)) => Some(certificate),
        _ => None,
    });
    items.collect()
}

/// The certificates the host trusts, a site's own among them; `$SSL_CERT_FILE` names others, as
/// it does for OpenSSL.
fn trusted() -> RootCerts {
    RootCerts::from(certificates(&bundle()).into_iter())
}

/// The file of those certificates, whole; nothing where the host has none.
fn bundle() -> Vec<u8> {
    let named = env::var("SSL_CERT_FILE").ok();
    let files = named.as_deref().into_iter().chain(BUNDLES);
    let mut read = files.filter_map(|path| fs::read(path).ok());
    read.next().unwrap_or_default()
}

/// The proxy the environment names for an address: `<scheme>_proxy`, then `all_proxy`, unless
/// `no_proxy` lists its host. A variable in lower case goes before the one in capitals.
fn proxy(url: &str) -> Option<Proxy> {
    let set = |name: &str| {
        let either = [name.to_owned(), name.to_uppercase()];
        either
            .iter()
            .find_map(|name| env::var(name).ok())
            .filter(|value| !value.is_empty())
    };
    let (scheme, rest) = url.split_once("://")?;
    let named = set(&format!("{scheme}_proxy")).or_else(|| set("all_proxy"))?;
    let address = rest.split(['/', '?', '#']).next().unwrap_or_default();
    if set("no_proxy").is_some_and(|listed| exempt(address, &listed)) {
        return None;
    }
    let whole = if named.contains("://") {
        named
    } else {
        format!("http://{named}")
    };
    Proxy::new(&whole).ok()
}

/// Whether a `no_proxy` list has an address (host, or host:port) or a domain it is in.
fn exempt(address: &str, listed: &str) -> bool {
    let address = address.to_lowercase();
    let host = address
        .rsplit_once(':')
        .map_or(address.as_str(), |(host, _)| host);
    listed.trim() == "*"
        || listed
            .split(',')
            .map(|name| name.trim().trim_start_matches('.').to_lowercase())
            .any(|name| {
                let within = |own: &str| {
                    own == name
                        || own
                            .strip_suffix(&name)
                            .is_some_and(|head| head.ends_with('.'))
                };
                !name.is_empty() && (within(host) || within(&address))
            })
}

fn answered(
    got: Result<ureq::http::Response<ureq::Body>, ureq::Error>,
    secure: bool,
) -> Result<Answer, Error> {
    let mut response = got.map_err(|error| Error {
        why: words(&error, secure),
        asked: asked(&error),
    })?;
    let status = response.status();
    let promised = response
        .headers()
        .get("content-length")
        .and_then(|value| value.to_str().ok()?.parse::<usize>().ok());
    let headers = response
        .headers()
        .iter()
        .map(|(name, value)| {
            let value = String::from_utf8_lossy(value.as_bytes()).into_owned();
            (name.as_str().to_owned(), value)
        })
        .collect();
    let mut body = Vec::new();
    let mut reader = response.body_mut().with_config().limit(LARGEST).reader();
    if let Err(error) = reader.read_to_end(&mut body) {
        let cut = is_cut(&error);
        let why = match promised.and_then(|promised| promised.checked_sub(body.len())) {
            Some(rest) if cut => format!(
                "IncompleteRead({} bytes read, {rest} more expected)",
                body.len()
            ),
            None if cut => format!("IncompleteRead({} bytes read)", body.len()),
            _ => words(&ureq::Error::from(error), secure),
        };
        return Err(Error { why, asked: true });
    }
    Ok(Answer {
        status: status.as_u16(),
        reason: status.canonical_reason().unwrap_or_default().to_owned(),
        body,
        headers,
    })
}

/// Whether the connection ended before the answer did.
fn is_cut(error: &io::Error) -> bool {
    error.kind() == io::ErrorKind::UnexpectedEof || error.to_string().contains("disconnected")
}

/// Whether a request may have reached the other end before it failed.
fn asked(error: &ureq::Error) -> bool {
    use io::ErrorKind::{
        AddrNotAvailable, ConnectionRefused, HostUnreachable, InvalidData, NetworkUnreachable,
    };
    match error {
        ureq::Error::Timeout(at) => !matches!(
            at,
            Timeout::Resolve | Timeout::Connect | Timeout::SendRequest | Timeout::SendBody
        ),
        // A certificate refused is data that is invalid.
        ureq::Error::Io(error) => {
            !matches!(
                error.kind(),
                AddrNotAvailable
                    | ConnectionRefused
                    | HostUnreachable
                    | InvalidData
                    | NetworkUnreachable
            ) && !error.to_string().starts_with("failed to lookup address")
        }
        _ => false,
    }
}

/// Why no answer came, as urllib says it.
fn words(error: &ureq::Error, secure: bool) -> String {
    match error {
        ureq::Error::Timeout(_) if secure && asked(error) => {
            "The read operation timed out".to_owned()
        }
        ureq::Error::Timeout(_) => "timed out".to_owned(),
        ureq::Error::Io(error) if is_cut(error) => NO_ANSWER.to_owned(),
        ureq::Error::HostNotFound => "[Errno -2] Name or service not known".to_owned(),
        ureq::Error::ConnectionFailed => "[Errno 111] Connection refused".to_owned(),
        ureq::Error::Io(error) if error.kind() == io::ErrorKind::TimedOut => "timed out".to_owned(),
        ureq::Error::Io(error) if error.kind() == io::ErrorKind::UnexpectedEof => {
            "Remote end closed connection without response".to_owned()
        }
        ureq::Error::Io(error) => {
            let said = error.to_string();
            match said.strip_prefix("failed to lookup address information: ") {
                Some(why) if why.starts_with("Name or service") => format!("[Errno -2] {why}"),
                Some(why) if why.starts_with("Temporary failure") => format!("[Errno -3] {why}"),
                Some(why) => why.to_owned(),
                None => numbered(error),
            }
        }
        other => other.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_listed_domain_takes_no_proxy() {
        for (address, listed, expected) in [
            ("metrics.example.org:9090", ".example.org", true),
            ("metrics.example.org", "localhost, example.org", true),
            ("badexample.org", "example.org", false),
            ("10.0.0.1:9090", "10.0.0.1:9090", true),
            ("anything", "*", true),
        ] {
            assert_eq!(exempt(address, listed), expected, "{address} in {listed}");
        }
    }
}
