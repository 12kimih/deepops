//! HTTP requests, each step of them bounded, with the host's certificates and proxies.
//!
//! The one crate that knows the HTTP library: its errors come out in the words Python's
//! urllib has for the same failure, which the programs print.

use std::env;
use std::fs;
use std::io::{self, Read as _};
use std::sync::Arc;
use std::time::Duration;

use ct_sys::exits::numbered;
use ureq::tls::{Certificate, PemItem, RootCerts, TlsConfig, parse_pem};
use ureq::{Agent, Proxy};

/// More than any answer of ours: past it something is wrong at the other end.
const LARGEST: u64 = 1 << 30;
/// The certificates a host trusts: the RHEL family's file, then the Debian family's.
const BUNDLES: [&str; 2] = [
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/certs/ca-certificates.crt",
];

/// No answer came; its text says why in one line.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub struct Error(String);

/// An answer, whatever its status is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Answer {
    pub status: u16,
    /// The status in words.
    pub reason: String,
    pub body: Vec<u8>,
}

impl Answer {
    pub fn is_success(&self) -> bool {
        (200..300).contains(&self.status)
    }
}

/// A client that waits so long for each step: the connection, each read, each write.
pub struct Client {
    timeout: Duration,
}

impl Client {
    pub fn new(timeout: Duration) -> Self {
        Client { timeout }
    }

    pub fn get(
        &self,
        url: &str,
        parameters: &[(&str, &str)],
        headers: &[(&str, &str)],
    ) -> Result<Answer, Error> {
        let mut request = self
            .agent(url)
            .get(url)
            .query_pairs(parameters.iter().copied());
        for (name, value) in headers {
            request = request.header(*name, *value);
        }
        answered(request.call())
    }

    pub fn post(&self, url: &str, body: &[u8], headers: &[(&str, &str)]) -> Result<Answer, Error> {
        let mut request = self.agent(url).post(url);
        for (name, value) in headers {
            request = request.header(*name, *value);
        }
        answered(request.send(body))
    }

    fn agent(&self, url: &str) -> Agent {
        let mut config = Agent::config_builder()
            .timeout_connect(Some(self.timeout))
            .timeout_per_read(Some(self.timeout))
            .timeout_per_write(Some(self.timeout))
            .http_status_as_error(false)
            .user_agent("deepops")
            .proxy(proxy(url));
        if url.starts_with("https:") {
            let tls = TlsConfig::builder()
                .unversioned_rustls_crypto_provider(Arc::new(
                    rustls::crypto::aws_lc_rs::default_provider(),
                ))
                .root_certs(trusted());
            config = config.tls_config(tls.build());
        }
        config.build().into()
    }
}

/// The certificates the host trusts, a site's own among them; `$SSL_CERT_FILE` names others, as
/// it does for OpenSSL.
fn trusted() -> RootCerts {
    let named = env::var("SSL_CERT_FILE").ok();
    let bundle = named
        .as_deref()
        .into_iter()
        .chain(BUNDLES)
        .find_map(|path| fs::read(path).ok())
        .unwrap_or_default();
    let certificates = parse_pem(&bundle).filter_map(|item| match item {
        Ok(PemItem::Certificate(certificate)) => Some(certificate),
        _ => None,
    });
    RootCerts::from(
        certificates
            .collect::<Vec<Certificate<'static>>>()
            .into_iter(),
    )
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

fn answered(got: Result<ureq::http::Response<ureq::Body>, ureq::Error>) -> Result<Answer, Error> {
    let mut response = got.map_err(|error| Error(words(&error)))?;
    let status = response.status();
    let promised = response
        .headers()
        .get("content-length")
        .and_then(|value| value.to_str().ok()?.parse::<usize>().ok());
    let mut body = Vec::new();
    let mut reader = response.body_mut().with_config().limit(LARGEST).reader();
    if let Err(error) = reader.read_to_end(&mut body) {
        let cut = error.kind() == io::ErrorKind::UnexpectedEof
            || error.to_string().contains("disconnected");
        return Err(Error(
            match promised.and_then(|promised| promised.checked_sub(body.len())) {
                Some(rest) if cut => format!(
                    "IncompleteRead({} bytes read, {rest} more expected)",
                    body.len()
                ),
                None if cut => format!("IncompleteRead({} bytes read)", body.len()),
                _ => words(&ureq::Error::from(error)),
            },
        ));
    }
    Ok(Answer {
        status: status.as_u16(),
        reason: status.canonical_reason().unwrap_or_default().to_owned(),
        body,
    })
}

/// Why no answer came, as urllib says it.
fn words(error: &ureq::Error) -> String {
    match error {
        ureq::Error::Timeout(_) => "timed out".to_owned(),
        ureq::Error::HostNotFound => "[Errno -2] Name or service not known".to_owned(),
        ureq::Error::ConnectionFailed => "[Errno 111] Connection refused".to_owned(),
        ureq::Error::Io(error) if error.kind() == io::ErrorKind::TimedOut => "timed out".to_owned(),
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
