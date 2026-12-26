//! The nftables tables the kernel lost, and the DNS servers that do not answer.

use std::collections::BTreeSet;
use std::fs;
use std::io::ErrorKind;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, SocketAddrV6, UdpSocket};
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::thread;
use std::time::Duration;

use ct_sys::{kept, procfs};
use ct_text::text::strip;
use indexmap::IndexMap;
use regex::Regex;

use super::Report;
use super::answers::Answers;
use super::config::Config;
use crate::fixed;

/// A table line of a ruleset (made, or with "delete"/"destroy" taken away again) or of
/// `nft list tables`.
static TABLE: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"(?m)^(delete |destroy )?table (\w+) (\w+)(?: \{\}| \{)?$"));
static NAMESERVER: LazyLock<Regex> = LazyLock::new(|| fixed(r"(?m)^\s*nameserver\s+(\S+)"));

/// A table: its family and its name.
type Table = (String, String);

/// The tables a text leaves, its lines read in order as nft applies them: a ruleset that makes a
/// table only to delete it (clearing what an older one loaded) leaves none.
fn tables_left(text: &str) -> BTreeSet<Table> {
    let mut left = BTreeSet::new();
    for line in TABLE.captures_iter(text) {
        let of = |place| line.get(place).map(|found| found.as_str().to_owned());
        let table = (of(2).unwrap_or_default(), of(3).unwrap_or_default());
        if line.get(1).is_some() {
            left.remove(&table);
        } else {
            left.insert(table);
        }
    }
    left
}

/// Each table a unit loaded (its note RUN/UNIT.loaded names the ruleset) that the kernel no
/// longer holds: somebody deleted it or flushed every rule, and the unit stays active.
pub(super) fn missing_tables(config: &Config, answers: &mut Answers, report: &mut Report) {
    // A host without the directory has no such unit.
    let notes = match kept::listed(Path::new(&config.run), ".loaded") {
        Ok(notes) => notes,
        Err(why) => {
            answers.unanswered("nft", &why.to_string());
            return;
        }
    };
    let mut meant = BTreeSet::new();
    for note in notes.iter().map(|name| Path::new(&config.run).join(name)) {
        let note = procfs::read(&note).unwrap_or_default();
        let ruleset = strip(&note)
            .split_once("  ")
            .map(|(_, path)| PathBuf::from(path));
        let ruleset = ruleset.filter(|path| path.as_os_str().to_string_lossy().ends_with(".nft"));
        if let Some(ruleset) = ruleset {
            meant.extend(tables_left(&procfs::read(&ruleset).unwrap_or_default()));
        }
    }
    if meant.is_empty() {
        return;
    }
    let Some(held) = answers.ask(&[&config.nft, "list", "tables"], "nft") else {
        return;
    };
    for (family, table) in meant.difference(&tables_left(&held)) {
        let labels = [("family", family.as_str()), ("table", table)];
        report.info("host_evidence_nft_table_missing_info", &labels);
    }
}

/// How long a DNS server has to answer, and how often it is asked: a datagram is lost now and
/// then, and the libc itself gives it five seconds.
const WAIT: Duration = Duration::from_secs(2);
const TRIES: usize = 3;
const PORT: u16 = 53;

/// Each nameserver of resolv.conf: whether it answers. The libc asks them in order and waits
/// five seconds for a silent one before the next, so every name still resolves and nothing
/// fails. They are asked at once: the silent ones cost a run [`WAIT`] times [`TRIES`] together,
/// not each.
pub(super) fn dns_servers(config: &Config, report: &mut Report) {
    let text = procfs::read(Path::new(&config.resolv_conf)).unwrap_or_default();
    let servers: IndexMap<&str, ()> = NAMESERVER
        .captures_iter(&text)
        .filter_map(|found| found.get(1).map(|server| (server.as_str(), ())))
        .collect();
    let is_up = |server: &str| address(server).is_some_and(answers);
    let up: Vec<bool> = thread::scope(|scope| {
        let asked: Vec<_> = servers
            .keys()
            .map(|server| scope.spawn(move || is_up(server)))
            .collect();
        // A thread that panicked ended the program: there is nothing else to join.
        let up = asked.into_iter().map(|one| one.join().unwrap_or(false));
        up.collect()
    });
    for (server, up) in servers.into_keys().zip(up) {
        report.put(
            "host_evidence_dns_server_up",
            &[("server", server)],
            u8::from(up),
        );
    }
}

/// A numeric address as the libc reads one: IPv4 in one to four parts, IPv6 with its interface.
fn address(server: &str) -> Option<SocketAddr> {
    if let Some(ip) = old_ipv4(server) {
        return Some((ip, PORT).into());
    }
    let (ip, interface) = server.split_once('%').unwrap_or((server, ""));
    let ip: Ipv6Addr = ip.parse().ok()?;
    if interface.is_empty() {
        return Some((IpAddr::from(ip), PORT).into());
    }
    let index = format!("/sys/class/net/{interface}/ifindex");
    let index = interface
        .parse()
        .ok()
        .or_else(|| strip(&fs::read_to_string(index).ok()?).parse().ok())?;
    Some(SocketAddrV6::new(ip, PORT, 0, index).into())
}

/// `inet_aton`: parts in decimal, octal (0...) or hexadecimal (0x...), the last taking the bytes
/// the others leave.
fn old_ipv4(text: &str) -> Option<Ipv4Addr> {
    let number = |part: &str| {
        let hexadecimal = part.strip_prefix("0x").or_else(|| part.strip_prefix("0X"));
        let (digits, radix) = match hexadecimal {
            Some(digits) => (digits, 16),
            None if part.len() > 1 && part.starts_with('0') => (part, 8),
            None => (part, 10),
        };
        let plain = digits.starts_with(|c: char| c.is_ascii_hexdigit());
        u32::from_str_radix(digits, radix).ok().filter(|_| plain)
    };
    let parts: Vec<u32> = text.split('.').map(number).collect::<Option<_>>()?;
    let (last, first) = parts.split_last().filter(|(_, first)| first.len() < 4)?;
    let mut whole = 0;
    let mut room = 32;
    for part in first {
        room -= 8;
        whole |= part.checked_shl(room).filter(|_| *part < 256)?;
    }
    let fits = room == 32 || last.checked_shr(room) == Some(0);
    fits.then(|| Ipv4Addr::from(whole | last))
}

/// Whether a server answers a DNS query (the root's name servers) at all.
fn answers(server: SocketAddr) -> bool {
    let id = std::process::id().to_be_bytes();
    let id = [id[2], id[3]];
    let question = [1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 1];
    let query: Vec<u8> = id.into_iter().chain(question).collect();
    let any = match server {
        SocketAddr::V4(_) => SocketAddr::from((Ipv4Addr::UNSPECIFIED, 0)),
        SocketAddr::V6(_) => SocketAddr::from((Ipv6Addr::UNSPECIFIED, 0)),
    };
    let ask = || -> std::io::Result<bool> {
        let socket = UdpSocket::bind(any)?;
        socket.set_read_timeout(Some(WAIT))?;
        // Another host's datagram is no answer then, and a closed port is refused.
        socket.connect(server)?;
        for _ in 0..TRIES {
            socket.send(&query)?;
            let mut answer = [0; 4096];
            match socket.recv(&mut answer) {
                Ok(count) if answer.get(..count).is_some_and(|got| got.starts_with(&id)) => {
                    return Ok(true);
                }
                Ok(_) => {}
                Err(error)
                    if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {}
                Err(error) => return Err(error),
            }
        }
        Ok(false)
    };
    // One that cannot be asked does not answer either.
    ask().unwrap_or(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn addresses_are_read_as_the_libc_does() {
        for (text, address) in [
            ("127.0.0.1", Some([127, 0, 0, 1])),
            ("127.1", Some([127, 0, 0, 1])),
            ("0x7f.0.0.010", Some([127, 0, 0, 8])),
            ("4294967295", Some([255; 4])),
            ("10.256", Some([10, 0, 1, 0])),
            ("300.1.1.1", None),
            ("1.2.3.256", None),
            ("1.2.3.4.5", None),
            ("", None),
            ("1..2", None),
            ("dns.example", None),
        ] {
            assert_eq!(old_ipv4(text), address.map(Ipv4Addr::from), "{text}");
        }
    }
}
