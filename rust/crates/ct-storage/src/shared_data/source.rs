//! Public sources only: an https address whose host leads to global addresses alone, checked
//! again at every redirect, and a connection to the very address that was checked.

use std::collections::BTreeMap;
use std::io::Read;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, ToSocketAddrs as _};
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_text::text::repr;
use ct_web::Download;

/// A read that stalls this long fails the download; the unit's own limit bounds it all.
const READ_TIMEOUT: Duration = Duration::from_secs(120);
const USER_AGENT: &str = "cluster-shared-data";
const HTTPS: u16 = 443;
/// How often one address may be led to again, and how many addresses in all.
const REPEATS: usize = 4;
const REDIRECTS: usize = 10;
/// The longest name of a file that is kept of an address.
const NAME_LENGTH: usize = 200;

/// The parts of an address, as Python's `urlsplit` cuts them.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Url {
    scheme: String,
    place: String,
    path: String,
    /// With its "?".
    query: String,
}

impl Url {
    /// None where the brackets of an IPv6 address do not match.
    fn split(text: &str) -> Option<Url> {
        let text = text.trim_start_matches(|c| c <= ' ');
        let text: String = text
            .chars()
            .filter(|c| !matches!(c, '\t' | '\r' | '\n'))
            .collect();
        let legal = |c: char| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.');
        let (scheme, rest) = match text.split_once(':') {
            Some((scheme, rest)) if !scheme.is_empty() && scheme.chars().all(legal) => {
                (scheme.to_lowercase(), rest)
            }
            _ => (String::new(), text.as_str()),
        };
        let (place, rest) = match rest.strip_prefix("//") {
            Some(rest) => rest.split_at(rest.find(['/', '?', '#']).unwrap_or(rest.len())),
            None => ("", rest),
        };
        if place.contains('[') != place.contains(']') {
            return None;
        }
        let rest = rest.split('#').next().unwrap_or_default();
        let (path, query) = rest.split_at(rest.find('?').unwrap_or(rest.len()));
        Some(Url {
            scheme,
            place: place.to_owned(),
            path: path.to_owned(),
            query: query.to_owned(),
        })
    }

    /// The name and the password before the host, None for one that is not there.
    fn account(&self) -> (Option<&str>, Option<&str>) {
        let Some((account, _)) = self.place.rsplit_once('@') else {
            return (None, None);
        };
        match account.split_once(':') {
            Some((name, password)) => (Some(name), Some(password)),
            None => (Some(account), None),
        }
    }

    /// The host in lower case, and what stands for a port behind it.
    fn host(&self) -> (String, Option<&str>) {
        let place = self
            .place
            .rsplit_once('@')
            .map_or(self.place.as_str(), |(_, host)| host);
        let (host, port) = match place.split_once('[') {
            Some((_, bracketed)) => {
                let (host, rest) = bracketed.split_once(']').unwrap_or((bracketed, ""));
                (host, rest.split_once(':').map(|(_, port)| port))
            }
            None => match place.split_once(':') {
                Some((host, port)) => (host, Some(port)),
                None => (place, None),
            },
        };
        (host.to_lowercase(), port.filter(|port| !port.is_empty()))
    }

    /// What is asked of the host: the path and the query.
    fn selector(&self) -> String {
        let slash = if self.path.starts_with('/') { "" } else { "/" };
        format!("{slash}{}{}", self.path, self.query)
    }

    fn text(&self) -> String {
        format!(
            "{}://{}{}{}",
            self.scheme, self.place, self.path, self.query
        )
    }

    /// Where a reference in an answer from this address leads (`urljoin`).
    fn join(&self, reference: &str) -> Option<Url> {
        let mut to = Url::split(reference)?;
        if !to.scheme.is_empty() && to.scheme != self.scheme {
            return Some(to);
        }
        to.scheme.clone_from(&self.scheme);
        if !to.place.is_empty() {
            return Some(to);
        }
        to.place.clone_from(&self.place);
        if to.path.is_empty() {
            to.path.clone_from(&self.path);
            if to.query.is_empty() {
                to.query.clone_from(&self.query);
            }
            return Some(to);
        }
        let whole = if to.path.starts_with('/') {
            to.path.clone()
        } else {
            let above = self.path.rsplit_once('/').map_or("", |(above, _)| above);
            format!("{above}/{}", to.path)
        };
        let mut steps: Vec<&str> = Vec::new();
        for step in whole.split('/').skip(1) {
            match step {
                ".." => _ = steps.pop(),
                "." => {}
                step => steps.push(step),
            }
        }
        if matches!(whole.rsplit('/').next(), Some("." | "..")) {
            steps.push("");
        }
        to.path = format!("/{}", steps.join("/"));
        Some(to)
    }
}

/// The networks of version 4 that are nobody's in public, by their first address and length
/// (the registries of special addresses, as Python's ipaddress has them).
const PRIVATE_4: [([u8; 4], u32); 13] = [
    ([0, 0, 0, 0], 8),
    ([10, 0, 0, 0], 8),
    ([100, 64, 0, 0], 10),
    ([127, 0, 0, 0], 8),
    ([169, 254, 0, 0], 16),
    ([172, 16, 0, 0], 12),
    ([192, 0, 0, 0], 24),
    ([192, 0, 2, 0], 24),
    ([192, 168, 0, 0], 16),
    ([198, 18, 0, 0], 15),
    ([198, 51, 100, 0], 24),
    ([203, 0, 113, 0], 24),
    ([240, 0, 0, 0], 4),
];
const PUBLIC_4: [[u8; 4]; 2] = [[192, 0, 0, 9], [192, 0, 0, 10]];
const PRIVATE_6: [([u16; 8], u32); 10] = [
    ([0, 0, 0, 0, 0, 0, 0, 1], 128),
    ([0; 8], 128),
    ([0x64, 0xff9b, 1, 0, 0, 0, 0, 0], 48),
    ([0x100, 0, 0, 0, 0, 0, 0, 0], 64),
    ([0x2001, 0, 0, 0, 0, 0, 0, 0], 23),
    ([0x2001, 0xdb8, 0, 0, 0, 0, 0, 0], 32),
    ([0x2002, 0, 0, 0, 0, 0, 0, 0], 16),
    ([0x3fff, 0, 0, 0, 0, 0, 0, 0], 20),
    ([0xfc00, 0, 0, 0, 0, 0, 0, 0], 7),
    ([0xfe80, 0, 0, 0, 0, 0, 0, 0], 10),
];
const PUBLIC_6: [([u16; 8], u32); 6] = [
    ([0x2001, 1, 0, 0, 0, 0, 0, 1], 128),
    ([0x2001, 1, 0, 0, 0, 0, 0, 2], 128),
    ([0x2001, 3, 0, 0, 0, 0, 0, 0], 32),
    ([0x2001, 4, 0x112, 0, 0, 0, 0, 0], 48),
    ([0x2001, 0x20, 0, 0, 0, 0, 0, 0], 28),
    ([0x2001, 0x30, 0, 0, 0, 0, 0, 0], 28),
];

/// The IPv4 address an IPv6 one stands for and leads to: a mapped one, a 6to4 one, and one a
/// NAT64 gateway makes (RFC 6052 2.1).
fn inside(address: Ipv6Addr) -> Option<Ipv4Addr> {
    let segments = address.segments();
    let of = |high: u16, low: u16| {
        let ([a, b], [c, d]) = (high.to_be_bytes(), low.to_be_bytes());
        Ipv4Addr::new(a, b, c, d)
    };
    match segments {
        [0, 0, 0, 0, 0, 0xffff, high, low] | [0x64, 0xff9b, 0, 0, 0, 0, high, low] => {
            Some(of(high, low))
        }
        [0x2002, high, low, ..] => Some(of(high, low)),
        _ => None,
    }
}

/// Whether an address is one host's on the public internet.
pub fn is_public(address: IpAddr) -> bool {
    match address {
        IpAddr::V4(address) => {
            let bits = address.to_bits();
            let within = |(first, length): &([u8; 4], u32)| {
                (bits ^ Ipv4Addr::from(*first).to_bits()) >> (32 - length) == 0
            };
            let private = !PUBLIC_4.contains(&address.octets()) && PRIVATE_4.iter().any(within);
            !private && !address.is_multicast()
        }
        IpAddr::V6(address) => {
            if let Some(inside) = inside(address) {
                return is_public(inside.into());
            }
            let bits = address.to_bits();
            let within = |(first, length): &([u16; 8], u32)| {
                (bits ^ Ipv6Addr::from(*first).to_bits()).checked_shr(128 - length) == Some(0)
            };
            let private = !PUBLIC_6.iter().any(within) && PRIVATE_6.iter().any(within);
            !private && !address.is_multicast()
        }
    }
}

fn refused<T>(why: String) -> Result<T, Failure> {
    Err(Failure::CannotRun(why))
}

/// Where a host leads, in the order of the addresses' texts.
fn resolve(host: &str, port: u16) -> Result<Vec<SocketAddr>, Failure> {
    let found = (host, port).to_socket_addrs().map_err(|error| {
        let said = error.to_string();
        let why = said.rsplit(": ").next().unwrap_or(&said);
        // getaddrinfo(3)'s own numbers, which Python shows.
        let number = match why {
            "Name or service not known" => "[Errno -2] ",
            "Temporary failure in name resolution" => "[Errno -3] ",
            "No address associated with hostname" => "[Errno -5] ",
            _ => "",
        };
        Failure::NoAnswer(format!("{host} does not resolve: {number}{why}"))
    })?;
    let by_text: BTreeMap<String, SocketAddr> = found
        .map(|address| (address.ip().to_string(), address))
        .collect();
    Ok(by_text.into_values().collect())
}

/// A public source, with where its host leads.
struct Source {
    url: Url,
    addresses: Vec<SocketAddr>,
}

/// The source an address names, or why it is none that is taken: https without credentials, of
/// one of `hosts` or below one (when any are named), leading to global addresses only.
fn checked(url: &str, hosts: &[String]) -> Result<Source, Failure> {
    let Some(parts) = Url::split(url) else {
        return refused(format!("not a URL: {}", repr(url)));
    };
    let (host, port) = parts.host();
    let (name, password) = parts.account();
    let given = |part: Option<&str>| part.is_some_and(|part| !part.is_empty());
    if parts.scheme != "https" || host.is_empty() || given(name) || given(password) {
        return refused(format!(
            "only an https URL without credentials: {}",
            repr(url)
        ));
    }
    let below = |own: &String| {
        let above = host.strip_suffix(own.as_str());
        above.is_some_and(|above| above.is_empty() || above.ends_with('.'))
    };
    if !hosts.is_empty() && !hosts.iter().any(below) {
        return refused(format!(
            "{host} is not one of the sources this cluster takes ({})",
            hosts.join(", ")
        ));
    }
    let port = match port.map(|port| (port, port.parse::<u16>())) {
        None | Some((_, Ok(0))) => HTTPS,
        Some((text, Ok(port))) if text.bytes().all(|b| b.is_ascii_digit()) => port,
        Some(_) => return refused(format!("not a URL: {}", repr(url))),
    };
    let addresses = resolve(&host, port)?;
    if addresses.is_empty() || !addresses.iter().all(|address| is_public(address.ip())) {
        let found: Vec<String> = addresses
            .iter()
            .map(|address| address.ip().to_string())
            .collect();
        return refused(format!(
            "{host} is not a public host ({})",
            found.join(", ")
        ));
    }
    Ok(Source {
        url: parts,
        addresses,
    })
}

/// Refuses an address that is no public source.
pub(super) fn check_public(url: &str, hosts: &[String]) -> Result<(), Failure> {
    checked(url, hosts).map(|_| ())
}

/// Refuses an address no request can be made of, in the words of Python's `http.client`.
fn check_selector(url: &Url) -> Result<(), Failure> {
    let selector = url.selector();
    if let Some(found) = selector.chars().find(|&c| c <= ' ' || c == '\u{7f}') {
        return Err(Failure::NoAnswer(format!(
            "URL can't contain control characters. {} (found at least {})",
            repr(&selector),
            repr(&found.to_string())
        )));
    }
    // The line as it is sent, whose first characters are "GET ".
    let odd = |c: char| !c.is_ascii();
    let Some(first) = selector.chars().position(odd) else {
        return Ok(());
    };
    let run: String = selector
        .chars()
        .skip(first)
        .take_while(|&c| odd(c))
        .collect();
    let (count, first) = (run.chars().count(), first + 4);
    let what = match (run.chars().next(), count) {
        (Some(one), 1) => {
            let n = u32::from(one);
            let shown = match n {
                0..=0xff => format!("\\x{n:02x}"),
                0x100..=0xffff => format!("\\u{n:04x}"),
                _ => format!("\\U{n:08x}"),
            };
            format!("character '{shown}' in position {first}")
        }
        _ => format!("characters in position {first}-{}", first + count - 1),
    };
    refused(format!(
        "'ascii' codec can't encode {what}: ordinal not in range(128)"
    ))
}

/// A redirect's reference with what no address may hold escaped (`quote` over the bytes the
/// header had).
fn quoted(reference: &str) -> String {
    let digit = |half: u8| char::from_digit(half.into(), 16).map(|c| c.to_ascii_uppercase());
    let mut out = String::new();
    for byte in reference.bytes() {
        if byte.is_ascii_graphic() {
            out.push(char::from(byte));
        } else {
            out.push('%');
            out.extend([byte >> 4, byte & 15].into_iter().filter_map(digit));
        }
    }
    out
}

/// An open download, and the address it came from in the end.
pub(super) struct Opened {
    pub(super) answer: Download,
    pub(super) url: String,
}

/// Opens a source, each redirect checked as the first address was. The connection goes to the
/// address that was checked, never to a second lookup that could answer otherwise.
pub(super) fn open(url: &str, hosts: &[String]) -> Result<Opened, Failure> {
    // Judged before anything is asked, as each redirect is below, and judged again where the
    // connection is made: only that second look's own address is connected to.
    checked(url, hosts)?;
    let mut url = url.to_owned();
    let mut visited: BTreeMap<String, usize> = BTreeMap::new();
    loop {
        let source = checked(&url, hosts)?;
        check_selector(&source.url)?;
        let no_answer = |why: String| Failure::NoAnswer(why);
        let Some(&address) = source.addresses.first() else {
            return Err(no_answer(format!("{url}: no address")));
        };
        let answer = Download::open(&source.url.text(), address, USER_AGENT, READ_TIMEOUT)
            .map_err(|error| no_answer(error.as_raised()))?;
        if (200..300).contains(&answer.status) {
            return Ok(Opened { answer, url });
        }
        let (status, reason) = (answer.status, &answer.reason);
        let failed = |why: String| Err(no_answer(format!("HTTP Error {status}: {why}")));
        let location = answer.location.as_deref();
        let Some(location) = location.filter(|_| matches!(status, 301 | 302 | 303 | 307)) else {
            return failed(reason.clone());
        };
        let Some(mut to) = Url::split(location) else {
            return refused("Invalid IPv6 URL".to_owned());
        };
        if !matches!(to.scheme.as_str(), "http" | "https" | "ftp" | "") {
            return failed(format!(
                "{reason} - Redirection to url '{location}' is not allowed"
            ));
        }
        if to.path.is_empty() && !to.place.is_empty() {
            "/".clone_into(&mut to.path);
        }
        let reference = if to.place.is_empty() && to.scheme.is_empty() {
            format!("{}{}", to.path, to.query)
        } else if to.scheme.is_empty() {
            format!("//{}{}{}", to.place, to.path, to.query)
        } else {
            to.text()
        };
        let Some(next) = source.url.join(&quoted(&reference)) else {
            return refused("Invalid IPv6 URL".to_owned());
        };
        let next = next.text();
        checked(&next, hosts)?;
        if visited.get(&next).is_some_and(|&times| times >= REPEATS) || visited.len() >= REDIRECTS {
            return failed(format!(
                "The HTTP server returned a redirect error that would lead to an infinite loop.\n\
                 The last 30x error message was:\n{reason}"
            ));
        }
        *visited.entry(next.clone()).or_default() += 1;
        url = next;
    }
}

/// The name of the file an address leads to: its last part, safe as one name; "download" when
/// there is none.
pub fn file_name(url: &str) -> String {
    let path = Url::split(url).map_or_else(String::new, |url| url.path);
    let last = path.rsplit('/').next().unwrap_or_default();
    let mut bytes = Vec::new();
    let mut rest = last.as_bytes();
    while let Some((&first, tail)) = rest.split_first() {
        let digits = tail.get(..2).filter(|_| first == b'%');
        let digits = digits.filter(|digits| digits.iter().all(u8::is_ascii_hexdigit));
        let escaped = digits
            .and_then(|digits| std::str::from_utf8(digits).ok())
            .and_then(|digits| u8::from_str_radix(digits, 16).ok());
        bytes.push(escaped.unwrap_or(first));
        rest = match escaped {
            Some(_) => tail.get(2..).unwrap_or_default(),
            None => tail,
        };
    }
    let safe = |c: char| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-');
    let name: String = String::from_utf8_lossy(&bytes)
        .chars()
        .map(|c| if safe(c) { c } else { '_' })
        .collect();
    let name: String = name
        .trim_start_matches('.')
        .chars()
        .take(NAME_LENGTH)
        .collect();
    if name.is_empty() {
        "download".to_owned()
    } else {
        name
    }
}

impl Read for Opened {
    fn read(&mut self, buffer: &mut [u8]) -> std::io::Result<usize> {
        self.answer.read(buffer)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reference_leads_from_where_it_stands() {
        let base = Url::split("https://a.example/x/y/z?q").unwrap();
        for (reference, to) in [
            ("https://b.example/n", "https://b.example/n"),
            ("//b.example/n", "https://b.example/n"),
            ("/n", "https://a.example/n"),
            ("n", "https://a.example/x/y/n"),
            ("../n?r", "https://a.example/x/n?r"),
            ("../../../n", "https://a.example/n"),
            ("?r", "https://a.example/x/y/z?r"),
            ("..", "https://a.example/x/"),
        ] {
            assert_eq!(base.join(reference).unwrap().text(), to, "{reference}");
        }
    }
}
