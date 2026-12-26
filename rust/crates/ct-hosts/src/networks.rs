//! Addresses and networks, read and written as Python's `ipaddress` does.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

/// An address, without the zone an IPv6 one may name (`fe80::1%eth0`); None for a text that is
/// none.
pub(crate) fn address(text: &str) -> Option<IpAddr> {
    let Some((own, zone)) = text.split_once('%') else {
        return text.parse().ok();
    };
    let own: Ipv6Addr = own.parse().ok()?;
    (!zone.is_empty() && !zone.contains('%')).then_some(own.into())
}

/// An address as Python writes it, its zone too; None for a text that is none.
pub(crate) fn shown(text: &str) -> Option<String> {
    let zone = text.find('%').and_then(|at| text.get(at..));
    address(text).map(|own| format!("{own}{}", zone.unwrap_or_default()))
}

/// The IPv4 address an IPv6 one stands for, else the address itself.
pub(crate) fn unmapped(address: IpAddr) -> IpAddr {
    match address {
        IpAddr::V6(own) => own.to_ipv4_mapped().map_or(address, IpAddr::V4),
        IpAddr::V4(_) => address,
    }
}

/// The addresses from the first to the last, of one version.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Network {
    pub(crate) first: IpAddr,
    pub(crate) last: IpAddr,
}

impl Network {
    /// `ip_network(text, strict=False)`: an address, with the length of its prefix or, for
    /// IPv4, a mask.
    pub(crate) fn read(text: &str) -> Option<Self> {
        let (own, prefix) = match text.split_once('/') {
            Some((own, prefix)) => (own, Some(prefix)),
            None => (text, None),
        };
        match address(own)? {
            IpAddr::V4(own) => {
                let bits = prefix.map_or(Some(32), |prefix| {
                    length(prefix, 32).or_else(|| masked(prefix.parse().ok()?))
                })?;
                let host = u32::MAX.checked_shr(bits).unwrap_or(0);
                let own = u32::from(own);
                Some(Network {
                    first: Ipv4Addr::from(own & !host).into(),
                    last: Ipv4Addr::from(own | host).into(),
                })
            }
            IpAddr::V6(own) => {
                let bits = prefix.map_or(Some(128), |prefix| length(prefix, 128))?;
                let host = u128::MAX.checked_shr(bits).unwrap_or(0);
                let own = u128::from(own);
                Some(Network {
                    first: Ipv6Addr::from(own & !host).into(),
                    last: Ipv6Addr::from(own | host).into(),
                })
            }
        }
    }

    pub(crate) fn holds(&self, address: IpAddr) -> bool {
        self.first.is_ipv4() == address.is_ipv4() && self.first <= address && address <= self.last
    }

    pub(crate) fn is_one_address(&self) -> bool {
        self.first == self.last
    }

    pub(crate) fn is_link_local(&self) -> bool {
        let link_local = |address| match address {
            IpAddr::V4(own) => Ipv4Addr::is_link_local(&own),
            IpAddr::V6(own) => own.is_unicast_link_local(),
        };
        link_local(self.first) && link_local(self.last)
    }
}

fn length(text: &str, most: u32) -> Option<u32> {
    let digits = !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit());
    text.parse().ok().filter(|bits| digits && *bits <= most)
}

/// The length of the prefix a netmask or a hostmask stands for.
fn masked(mask: Ipv4Addr) -> Option<u32> {
    let mask = u32::from(mask);
    let ones = mask.leading_ones();
    if mask.checked_shl(ones).unwrap_or(0) == 0 {
        return Some(ones);
    }
    let zeros = mask.leading_zeros();
    (mask.checked_shl(zeros).unwrap_or(0).count_ones() == 32 - zeros).then_some(zeros)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn networks_are_read_as_python_reads_them() {
        let read = |text| Network::read(text).map(|own| format!("{} {}", own.first, own.last));
        for (text, network) in [
            ("10.0.0.7/16", Some("10.0.0.0 10.0.255.255")),
            ("10.0.0.7", Some("10.0.0.7 10.0.0.7")),
            ("0.0.0.0/0", Some("0.0.0.0 255.255.255.255")),
            ("10.0.0.7/255.255.255.0", Some("10.0.0.0 10.0.0.255")),
            ("10.0.0.7/0.0.0.255", Some("10.0.0.0 10.0.0.255")),
            ("10.0.0.7/255.0.255.0", None),
            ("10.0.0.7/33", None),
            ("10.0.0.7/+8", None),
            ("010.0.0.7", None),
            (
                "2001:db8::1/32",
                Some("2001:db8:: 2001:db8:ffff:ffff:ffff:ffff:ffff:ffff"),
            ),
            ("::/0", Some(":: ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff")),
            ("fe80::7%eth0/64", Some("fe80:: fe80::ffff:ffff:ffff:ffff")),
            ("fe80::7%/64", None),
            ("fe80::7%a%b", None),
            ("10.0.0.7%eth0", None),
            ("nope", None),
            ("", None),
        ] {
            assert_eq!(read(text).as_deref(), network, "{text}");
        }
    }

    #[test]
    fn an_ipv4_address_inside_an_ipv6_one_is_that() {
        let read = |text| address(text).unwrap();
        assert_eq!(unmapped(read("::ffff:10.0.0.1")), read("10.0.0.1"));
        assert_eq!(unmapped(read("::1")), read("::1"));
    }
}
