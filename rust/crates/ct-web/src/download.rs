//! One GET whose connection goes to an address judged before, its body read as it comes.
//!
//! A name looked up twice may answer otherwise the second time: who may not reach every address
//! looks the name up once, judges what it leads to, and connects there. The certificate is
//! still the name's. No proxy is used and no redirect followed: where to go next is the
//! caller's to judge.

use std::fmt;
use std::io::{self, Read};
use std::net::SocketAddr;
use std::time::Duration;

use ureq::Agent;
use ureq::config::Config;
use ureq::http::Uri;
use ureq::unversioned::resolver::{ResolvedSocketAddrs, Resolver};
use ureq::unversioned::transport::{DefaultConnector, NextTimeout};

use crate::{Error, asked, safely, secure, words};

/// Answers every name with the one address.
#[derive(Debug)]
struct Pinned(SocketAddr);

impl Resolver for Pinned {
    fn resolve(
        &self,
        _uri: &Uri,
        _config: &Config,
        _timeout: NextTimeout,
    ) -> Result<ResolvedSocketAddrs, ureq::Error> {
        let mut addresses = self.empty();
        addresses.push(self.0);
        Ok(addresses)
    }
}

/// An answer whose body is still to be read.
pub struct Download {
    pub status: u16,
    /// The status in words.
    pub reason: String,
    /// Where a redirect leads.
    pub location: Option<String>,
    /// The size the server promised.
    pub length: Option<u64>,
    body: ureq::BodyReader<'static>,
}

impl fmt::Debug for Download {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Download")
            .field("status", &self.status)
            .field("length", &self.length)
            .finish_non_exhaustive()
    }
}

impl Download {
    /// Asks for an address of the web at `address`, waiting so long for each step.
    pub fn open(
        url: &str,
        address: SocketAddr,
        user_agent: &str,
        timeout: Duration,
    ) -> Result<Self, Error> {
        let config = Agent::config_builder()
            .timeout_connect(Some(timeout))
            .timeout_per_read(Some(timeout))
            .timeout_per_write(Some(timeout))
            .http_status_as_error(false)
            .max_redirects(0)
            .max_redirects_will_error(false)
            .user_agent(user_agent)
            .proxy(None)
            .tls_config(safely(None))
            .build();
        let agent = Agent::with_parts(config, DefaultConnector::default(), Pinned(address));
        let answer = agent.get(url).header("Accept-Encoding", "identity").call();
        let answer = answer.map_err(|error| Error {
            why: words(&error, secure(url)),
            asked: asked(&error),
        })?;
        let header = |name: &str| {
            let value = answer.headers().get(name)?;
            Some(String::from_utf8_lossy(value.as_bytes()).into_owned())
        };
        let status = answer.status();
        Ok(Download {
            status: status.as_u16(),
            reason: status.canonical_reason().unwrap_or_default().to_owned(),
            location: header("location").or_else(|| header("uri")),
            length: header("content-length").and_then(|length| length.trim().parse().ok()),
            body: answer.into_body().into_reader(),
        })
    }
}

impl Read for Download {
    /// An end before the promised size reads as an end: who asks compares the two.
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        match self.body.read(buffer) {
            Err(error) if self.length.is_some() && crate::is_cut(&error) => Ok(0),
            read => read,
        }
    }
}
