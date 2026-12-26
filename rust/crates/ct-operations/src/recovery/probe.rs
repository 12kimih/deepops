//! What a node and its BMC say.

use std::collections::BTreeSet;
use std::io;
use std::net::{SocketAddr, TcpStream, ToSocketAddrs as _};
use std::time::Duration;

use ct_sys::exits::numbered;
use ct_sys::proc::{Call, outcome};
use ct_text::text::words;
use nix::errno::Errno;

use super::config::{Bmc, Config};

/// Longer than the three seconds after which the kernel gives up finding the node on its own
/// network and ping says so.
const PING_SECONDS: u64 = 4;
const TCP_SECONDS: u64 = 3;
const BMC_SECONDS: u64 = 30;

/// What ping ends with where the host answered, and where it heard nothing. Anything else is a
/// ping that did not ask: none here, no route, a name nobody knows.
const REPLY: i32 = 0;
const NO_REPLY: i32 = 1;
/// What it says where nobody on the host's network has the address.
const UNREACHABLE: &str = "Destination Host Unreachable";

/// What comes back from a host on one way it is asked, or on all of them.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Answer {
    /// Anything of its own: a refusal is its kernel's answer as much as an accepted connection,
    /// and so is its firewall's no.
    Alive,
    Silent,
    /// The network says that nobody has the address: a dead node's silence.
    Nowhere,
    /// It could not be asked, with why: that is no silence of the host's.
    Unasked(String),
}

/// What the host at an address gives on a ping and on each of the ports: alive with any sign of
/// life, silent with silence on every way.
pub(super) fn answer(address: &str, ports: &[u16]) -> Answer {
    let seen = pinged(address);
    let mut unasked = Vec::new();
    match &seen {
        Answer::Alive => return Answer::Alive,
        Answer::Unasked(why) => unasked.push(why.clone()),
        Answer::Silent | Answer::Nowhere => {}
    }
    for &port in ports {
        match knocked(address, port) {
            Answer::Alive => return Answer::Alive,
            Answer::Unasked(why) => unasked.push(why),
            // The kernel says the same for a firewall's "prohibited", which the node's own may
            // have sent: only what the ping was told too is nobody there.
            Answer::Nowhere if seen != Answer::Nowhere => unasked.push(format!(
                "port {port}: no route to host, which the ping was not told"
            )),
            Answer::Silent | Answer::Nowhere => {}
        }
    }
    if unasked.is_empty() {
        Answer::Silent
    } else {
        Answer::Unasked(unasked.join("; "))
    }
}

fn pinged(address: &str) -> Answer {
    let wait = PING_SECONDS.to_string();
    let ping = outcome(Call::new(
        ["ping", "-n", "-c", "1", "-W", &wait, address],
        Duration::from_secs(PING_SECONDS + 3),
    ));
    if ping.status == REPLY {
        return Answer::Alive;
    }
    // One that may not send ends with "no reply" too, and says why.
    if ping.status != NO_REPLY || !ping.stderr.is_empty() {
        let ended = format!("ping ended with {}", ping.status);
        let said = [ping.stderr, ping.stdout, ended];
        let said = said.into_iter().find(|said| !said.is_empty());
        return Answer::Unasked(said.unwrap_or_default());
    }
    read(&ping.stdout)
}

/// What a ping without a reply was told: "PING n1 (192.0.2.7) 56(84) bytes of data.", then "From
/// 192.0.2.1 `icmp_seq=1` Destination Host Unreachable" for each word of somebody's.
fn read(said: &str) -> Answer {
    let asked = said.split('(').skip(1).find_map(|rest| {
        let (inside, _) = rest.split_once(')')?;
        (!inside.is_empty()).then_some(inside)
    });
    let mut silence = Answer::Silent;
    for line in said.lines() {
        let Some((sender, words)) = told(line) else {
            continue;
        };
        if asked == Some(sender) {
            return Answer::Alive;
        }
        if words != UNREACHABLE {
            return Answer::Unasked(format!("ping: {sender}: {words}"));
        }
        silence = Answer::Nowhere;
    }
    silence
}

/// Who sent an ICMP error, and its words.
fn told(line: &str) -> Option<(&str, &str)> {
    let (sender, rest) = line.strip_prefix("From ")?.split_once(' ')?;
    let (number, words) = rest.strip_prefix("icmp_seq=")?.split_once(' ')?;
    let counted = !number.is_empty() && number.bytes().all(|b| b.is_ascii_digit());
    (counted && !sender.is_empty()).then_some((sender, words))
}

/// What a TCP connection to a port meets, at each address a name has.
fn knocked(address: &str, port: u16) -> Answer {
    let places: BTreeSet<SocketAddr> = match (address, port).to_socket_addrs() {
        Ok(places) => places.collect(),
        Err(error) => return Answer::Unasked(format!("port {port}: {}", unknown(&error))),
    };
    let (mut silence, mut unasked) = (None, None);
    for place in places {
        let Err(error) = TcpStream::connect_timeout(&place, Duration::from_secs(TCP_SECONDS))
        else {
            return Answer::Alive;
        };
        match error.raw_os_error().map(Errno::from_raw) {
            // The node itself said no.
            Some(Errno::ECONNREFUSED | Errno::ECONNRESET | Errno::ECONNABORTED | Errno::EPIPE) => {
                return Answer::Alive;
            }
            Some(Errno::EHOSTUNREACH) => silence = Some(Answer::Nowhere),
            Some(Errno::ETIMEDOUT) => _ = silence.get_or_insert(Answer::Silent),
            _ if error.kind() == io::ErrorKind::TimedOut => {
                _ = silence.get_or_insert(Answer::Silent);
            }
            _ => unasked = Some(format!("port {port}: {}", numbered(&error))),
        }
    }
    match (unasked, silence) {
        (Some(why), _) => Answer::Unasked(why),
        (None, Some(silence)) => silence,
        (None, None) => Answer::Unasked(String::new()),
    }
}

/// Why a name has no address, as the C library numbers it.
fn unknown(error: &io::Error) -> String {
    let said = error.to_string();
    let why = said
        .strip_prefix("failed to lookup address information: ")
        .unwrap_or(&said);
    let number = match why {
        "Name or service not known" => -2,
        "Temporary failure in name resolution" => -3,
        "No address associated with hostname" => -5,
        _ => return numbered(error),
    };
    format!("[Errno {number}] {why}")
}

/// What a BMC is asked of the chassis power.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Ask {
    Status,
    Cycle,
}

/// What ipmitool said to it, an error where it failed. The password goes in its environment,
/// where another variable would win over it and is taken out.
pub(super) fn ask(bmc: &Bmc, config: &Config, ask: Ask) -> Result<String, String> {
    let cipher = config.cipher_suite.to_string();
    let word = match ask {
        Ask::Status => "status",
        Ask::Cycle => "cycle",
    };
    let argv = [
        "ipmitool",
        "-I",
        "lanplus",
        "-C",
        &cipher,
        "-H",
        &bmc.address,
        "-U",
        &bmc.user,
        "-E",
        "chassis",
        "power",
        word,
    ];
    let done = outcome(
        Call::new(argv, Duration::from_secs(BMC_SECONDS))
            .without_env("IPMITOOL_PASSWORD")
            .env("IPMI_PASSWORD", &bmc.password),
    );
    let said = if done.stdout.is_empty() {
        done.stderr
    } else {
        done.stdout
    };
    if done.status == 0 {
        Ok(said)
    } else {
        Err(said)
    }
}

/// The chassis power by `chassis power status` ("Chassis Power is on"), None where it says
/// neither.
pub(super) fn power_on(text: &str) -> Option<bool> {
    match words(&text.to_lowercase()).last().copied() {
        Some("on") => Some(true),
        Some("off") => Some(false),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const BEGIN: &str = "PING n1 (192.0.2.7) 56(84) bytes of data.";

    #[test]
    fn what_the_node_itself_sends_is_life() {
        let from =
            |who: &str, words: &str| read(&format!("{BEGIN}\nFrom {who} icmp_seq=1 {words}"));
        assert_eq!(read(BEGIN), Answer::Silent);
        assert_eq!(from("192.0.2.1", UNREACHABLE), Answer::Nowhere);
        assert_eq!(from("192.0.2.7", UNREACHABLE), Answer::Alive);
        assert_eq!(from("192.0.2.7", "Packet filtered"), Answer::Alive);
        let filtered = Answer::Unasked("ping: 192.0.2.1: Packet filtered".to_owned());
        assert_eq!(from("192.0.2.1", "Packet filtered"), filtered);
    }

    #[test]
    fn an_address_of_the_sixth_version_is_read_too() {
        let said = "PING n1(n1 (2001:db8::7)) 56 data bytes\nFrom 2001:db8::7 icmp_seq=1 Destination unreachable: Port unreachable";
        assert_eq!(read(said), Answer::Alive);
    }

    #[test]
    fn a_refused_connection_is_life() {
        let taking = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = taking.local_addr().unwrap().port();
        assert_eq!(knocked("127.0.0.1", port), Answer::Alive);
        drop(taking);
        assert_eq!(knocked("127.0.0.1", port), Answer::Alive);
    }
}
