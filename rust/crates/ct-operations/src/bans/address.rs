//! IP addresses and networks, read and written as Python's `ipaddress` does.

use std::fmt;
use std::net::{Ipv4Addr, Ipv6Addr};

use ct_text::chars::is_space;

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Address {
    V4(Ipv4Addr),
    /// With the zone after its "%", if it names one.
    V6(Ipv6Addr, Option<String>),
}

impl Address {
    /// None for a text that is no address.
    pub(super) fn read(text: &str) -> Option<Self> {
        if let Ok(address) = text.parse() {
            return Some(Address::V4(address));
        }
        let (address, zone) = match text.split_once('%') {
            Some((address, zone)) => (address, Some(zone)),
            None => (text, None),
        };
        if zone.is_some_and(|zone| zone.is_empty() || zone.contains(['%', '/'])) {
            return None;
        }
        let address = address.parse().ok()?;
        Some(Address::V6(address, zone.map(str::to_owned)))
    }

    /// The IPv4 address one of IPv6 only maps (`::ffff:192.0.2.7`), as fail2ban bans and ignores
    /// it: compared as written it is in no network of the ignored ones, the cluster's own.
    pub(super) fn unmapped(self) -> Self {
        match self {
            Address::V6(address, _) => match address.to_ipv4_mapped() {
                Some(mapped) => Address::V4(mapped),
                None => self,
            },
            Address::V4(_) => self,
        }
    }

    /// Its bits, and how many there are.
    fn bits(&self) -> (u128, u32) {
        match self {
            Address::V4(address) => (address.to_bits().into(), Ipv4Addr::BITS),
            Address::V6(address, _) => (address.to_bits(), Ipv6Addr::BITS),
        }
    }
}

impl fmt::Display for Address {
    /// One way for every address: groups in lower case, the first of the longest runs of zeros
    /// left out. An IPv4 address is written with dots inside one of IPv6 where that only maps it
    /// (`::ffff:192.0.2.7`), and in groups in any other, where the standard library has dots too.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (address, zone) = match self {
            Address::V4(address) => return write!(f, "{address}"),
            Address::V6(address, zone) => (address, zone),
        };
        let zone = zone
            .as_ref()
            .map_or(String::new(), |zone| format!("%{zone}"));
        if let Some(mapped) = address.to_ipv4_mapped() {
            return write!(f, "::ffff:{mapped}{zone}");
        }
        let groups = address.segments();
        let run = |start: usize| groups.iter().skip(start).take_while(|&&g| g == 0).count();
        let longest = (0..groups.len()).map(run).max().unwrap_or(0);
        let written = |groups: &mut dyn Iterator<Item = &u16>| {
            let groups: Vec<String> = groups.map(|group| format!("{group:x}")).collect();
            groups.join(":")
        };
        // A single group of zeros is written.
        match (0..groups.len()).find(|&start| longest > 1 && run(start) == longest) {
            Some(start) => write!(
                f,
                "{}::{}",
                written(&mut groups.iter().take(start)),
                written(&mut groups.iter().skip(start + longest))
            )?,
            None => f.write_str(&written(&mut groups.iter()))?,
        }
        f.write_str(&zone)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Network {
    address: Address,
    prefix: u32,
}

impl Network {
    fn read(text: &str) -> Option<Self> {
        let (address, prefix) = match text.split_once('/') {
            Some((address, prefix)) => (address, Some(prefix)),
            None => (text, None),
        };
        let address = Address::read(address)?;
        let (_, most) = address.bits();
        let prefix = match prefix {
            None => most,
            Some(prefix) if prefix.bytes().all(|b| b.is_ascii_digit()) => prefix.parse().ok()?,
            Some(_) => return None,
        };
        (prefix <= most).then_some(Network { address, prefix })
    }

    pub(super) fn holds(&self, address: &Address) -> bool {
        let ((own, most), (bits, of)) = (self.address.bits(), address.bits());
        // Nothing is left to compare of a network of every address.
        most == of && (own ^ bits).checked_shr(most - self.prefix).unwrap_or(0) == 0
    }
}

/// The networks and addresses in a text, each up to a blank or the end; what only looks like one
/// is left out.
pub(super) fn networks(text: &str) -> Vec<Network> {
    text.split(is_space)
        .filter_map(network_at_end)
        .filter_map(Network::read)
        .collect()
}

/// The longest end of a word that is an address's letters, a prefix after them or not.
fn network_at_end(word: &str) -> Option<&str> {
    let letter = |c: char| c.is_ascii_hexdigit() || matches!(c, ':' | '.');
    let start = |text: &str| text.trim_end_matches(letter).len();
    let with_prefix = word.rsplit_once('/').filter(|(address, prefix)| {
        !prefix.is_empty()
            && prefix.bytes().all(|b| b.is_ascii_digit())
            && start(address) < address.len()
    });
    let from = with_prefix.map_or_else(|| start(word), |(address, _)| start(address));
    word.get(from..).filter(|found| !found.is_empty())
}
