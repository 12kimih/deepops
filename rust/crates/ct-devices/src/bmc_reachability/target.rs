//! The address of a BMC as a config gives it.

use std::fs;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, SocketAddrV6};

use ct_text::Json;

use crate::said::said;

/// An address, and how it was written.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Target {
    written: String,
    address: Option<IpAddr>,
    /// The interface of a link's own IPv6 address, by its name or its number.
    scope: Option<String>,
}

impl Target {
    /// The address a value is, None for one that is none. A whole number is an address too.
    pub(super) fn of(value: &Json) -> Option<Self> {
        let (address, scope) = match value {
            Json::Str(text) => match text.split_once('%') {
                Some((address, scope)) if !scope.is_empty() && !scope.contains('%') => (
                    Some(IpAddr::V6(address.parse().ok()?)),
                    Some(scope.to_owned()),
                ),
                Some(_) => return None,
                None => (Some(text.parse().ok()?), None),
            },
            // BUG(port): a flag passes for a number, and nothing answers under its name.
            Json::Bool(_) => (None, None),
            Json::Int(number) => {
                let number = u128::try_from(*number).ok()?;
                // One past 32 bits is of IPv6, which nobody writes so: no socket takes it.
                let v4 = u32::try_from(number).ok();
                (v4.map(|bits| Ipv4Addr::from_bits(bits).into()), None)
            }
            Json::Big(digits) => {
                digits.parse::<u128>().ok()?;
                (None, None)
            }
            _ => return None,
        };
        Some(Target {
            written: said(value),
            address,
            scope,
        })
    }

    pub(super) fn written(&self) -> &str {
        &self.written
    }

    /// Where a packet for it goes.
    pub(super) fn place(&self, port: u16) -> Option<SocketAddr> {
        match (self.address?, &self.scope) {
            (IpAddr::V6(address), Some(scope)) => {
                let place = SocketAddrV6::new(address, port, 0, interface(address, scope)?);
                Some(place.into())
            }
            (address, _) => Some((address, port).into()),
        }
    }
}

/// The number of an interface.
fn interface(address: Ipv6Addr, scope: &str) -> Option<u32> {
    if !address.is_unicast_link_local() {
        return scope.parse().ok();
    }
    let numbered = || {
        let text = fs::read_to_string(format!("/sys/class/net/{scope}/ifindex")).ok()?;
        ct_text::text::strip(&text).parse().ok()
    };
    scope.parse().ok().or_else(numbered)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_address_is_whole_or_refused() {
        let of = |text: &str| Target::of(&text.into());
        for wrong in [
            "",
            "bmc-1",
            "127.0.0.01",
            " 127.0.0.1",
            "::g",
            "fe80::1%",
            "1.2.3.4%x",
        ] {
            assert_eq!(of(wrong), None, "{wrong}");
        }
        let link = of("fe80::1%3").and_then(|target| target.place(623));
        assert_eq!(
            link.map(|at| at.to_string()).as_deref(),
            Some("[fe80::1%3]:623")
        );
    }
}
