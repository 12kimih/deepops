//! bmc-reachability: whether each host's BMC answers on the BMC network, for `node_exporter`.
//!
//! A BMC whose cable is out or whose LAN stack hangs is otherwise found only when someone needs
//! it. This sends each an RMCP presence ping, as ipmitool does before a session: it needs no
//! credentials and no privilege, and only the BMC itself answers it. As ipmitool, it does not
//! read the pong's IANA number, which some firmware sends in the other byte order.

mod target;

use std::collections::{BTreeMap, HashMap};
use std::io;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, UdpSocket};
use std::os::fd::AsFd as _;
use std::path::Path;
use std::process::ExitCode;
use std::time::{Duration, Instant};

use ct_cli::run_main;
use ct_prom::textfile::line;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, signals, time};
use ct_text::Json;
use nix::errno::Errno;
use nix::poll::{PollFd, PollFlags, poll};

use target::Target;

const NAME: &str = "bmc-reachability";
const PORT: u16 = 623;
/// The ASF enterprise number of a presence ping.
const ASF_IANA: [u8; 4] = [0x00, 0x00, 0x11, 0xbe];
const RMCP_VERSION: u8 = 0x06;
const RMCP_ASF: u8 = 0x06;
const PING: u8 = 0x80;
const PONG: u8 = 0x40;

pub(crate) fn main(words: &[String]) -> ExitCode {
    let (config, textfile) = match words {
        [config, textfile] if !words.iter().any(|word| word.starts_with('-')) => (config, textfile),
        _ => {
            output::say("usage: bmc-reachability CONFIG.json PATH  (a node_exporter textfile)");
            return ExitCode::from(CANNOT_RUN);
        }
    };
    run_main(NAME, || {
        let config = Config::load(config)?;
        let answered = probe(&config)?;
        files::write_atomic(
            Path::new(textfile),
            &text(&config.targets, &answered),
            0o644,
        )?;
        Ok(OK)
    })
}

struct Config {
    /// By the inventory's name of the host whose BMC it is.
    targets: BTreeMap<String, Target>,
    /// How long each round's pongs are waited for.
    timeout: Duration,
    attempts: i64,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[("targets", Kind::Map)],
                optional: &[("timeout_seconds", Kind::Number), ("attempts", Kind::Whole)],
                retired: &[],
            },
        )?;
        let wrong = |what: &str| Failure::CannotRun(format!("{path}: {what}"));
        let mut targets = BTreeMap::new();
        for (host, address) in config
            .get("targets")
            .and_then(Json::as_map)
            .into_iter()
            .flatten()
        {
            let target = Target::of(address).ok_or_else(|| {
                wrong(&format!(
                    "targets: {host}: {} is not an address",
                    address.repr()
                ))
            })?;
            targets.insert(host.to_owned(), target);
        }
        let number = |key| config.get(key).and_then(Json::as_float);
        let timeout = number("timeout_seconds").unwrap_or(1.0);
        let attempts = config.get("attempts").and_then(Json::as_int).unwrap_or(3);
        if timeout <= 0.0 || attempts < 1 {
            return Err(wrong(
                "timeout_seconds must be above 0 and attempts at least 1",
            ));
        }
        Ok(Config {
            targets,
            // One past what a duration holds is as good as for ever.
            timeout: Duration::try_from_secs_f64(timeout).unwrap_or(Duration::MAX),
            attempts,
        })
    }
}

/// A presence ping: the RMCP header (version, reserved, sequence, class), then the ASF header
/// (number, type, tag, reserved, length of the data).
fn ping(tag: u8) -> [u8; 12] {
    let [a, b, c, d] = ASF_IANA;
    [RMCP_VERSION, 0, 0xff, RMCP_ASF, a, b, c, d, PING, tag, 0, 0]
}

/// The tag of a presence pong; None for any other packet.
fn pong_tag(packet: &[u8]) -> Option<u8> {
    match packet {
        [
            RMCP_VERSION,
            _,
            _,
            RMCP_ASF,
            _,
            _,
            _,
            _,
            PONG,
            tag,
            _,
            _,
            ..,
        ] => Some(*tag),
        _ => None,
    }
}

/// One host's probe.
struct Probe<'c> {
    host: &'c str,
    /// Where its BMC is, None for an address no socket takes.
    at: Option<SocketAddr>,
    tag: u8,
    answered: bool,
}

/// Whether each host's BMC answered, in the hosts' order: a ping to each that has not yet, each
/// round, and the pongs gathered after it, from one socket per address family.
fn probe(config: &Config) -> Result<Vec<bool>, Failure> {
    let mut probes: Vec<Probe<'_>> = config
        .targets
        .iter()
        .zip((0..=u8::MAX).cycle())
        .map(|((host, target), tag)| Probe {
            host,
            at: target.place(PORT),
            tag,
            answered: false,
        })
        .collect();
    // Of two hosts with one address the later is asked for its pongs.
    let hosts: HashMap<IpAddr, usize> = probes
        .iter()
        .enumerate()
        .filter_map(|(number, probe)| Some((probe.at?.ip(), number)))
        .collect();
    let sockets = Sockets::open(&probes)?;
    for _ in 0..config.attempts {
        let waiting: Vec<(&UdpSocket, SocketAddr, u8)> = probes
            .iter()
            .filter(|probe| !probe.answered)
            .filter_map(|probe| {
                let at = probe.at?;
                Some((sockets.of(at)?, at, probe.tag))
            })
            .collect();
        if waiting.is_empty() {
            break;
        }
        for (socket, at, tag) in waiting {
            // One without a route now is not answered.
            drop(socket.send_to(&ping(tag), at));
        }
        let until = Instant::now().checked_add(config.timeout);
        while !probes.iter().all(|probe| probe.answered) {
            let Some(pongs) = sockets.gather(until)? else {
                break;
            };
            for (from, tag) in pongs {
                let probe = hosts.get(&from).and_then(|&number| probes.get_mut(number));
                if let Some(probe) = probe.filter(|probe| tag == Some(probe.tag)) {
                    probe.answered = true;
                }
            }
        }
    }
    debug_assert!(probes.iter().map(|probe| probe.host).is_sorted());
    Ok(probes.iter().map(|probe| probe.answered).collect())
}

/// Who a packet is from, and the tag of a pong.
type Packet = (IpAddr, Option<u8>);

/// A socket for each address family that some BMC has.
struct Sockets {
    v4: Option<UdpSocket>,
    v6: Option<UdpSocket>,
}

impl Sockets {
    fn open(probes: &[Probe<'_>]) -> Result<Self, Failure> {
        let open = |any: IpAddr| -> Option<UdpSocket> {
            let wanted =
                |probe: &Probe<'_>| probe.at.is_some_and(|at| at.is_ipv4() == any.is_ipv4());
            if !probes.iter().any(wanted) {
                return None;
            }
            // A host without this family's stack leaves those BMCs unanswered.
            UdpSocket::bind((any, 0)).ok()
        };
        let sockets = Sockets {
            v4: open(Ipv4Addr::UNSPECIFIED.into()),
            v6: open(Ipv6Addr::UNSPECIFIED.into()),
        };
        for socket in sockets.all() {
            // A packet the kernel drops after saying it is there must not hold the round.
            socket
                .set_nonblocking(true)
                .map_err(|error| Failure::File { path: None, error })?;
        }
        Ok(sockets)
    }

    fn all(&self) -> impl Iterator<Item = &UdpSocket> {
        [&self.v4, &self.v6].into_iter().flatten()
    }

    fn of(&self, at: SocketAddr) -> Option<&UdpSocket> {
        if at.is_ipv4() { &self.v4 } else { &self.v6 }.as_ref()
    }

    /// The packets that are there, waited for until a time: who each is from and the tag of a
    /// pong. None once the time is over.
    fn gather(&self, until: Option<Instant>) -> Result<Option<Vec<Packet>>, Failure> {
        signals::check()?;
        let left = until.map_or(Duration::MAX, |until| {
            until.saturating_duration_since(Instant::now())
        });
        if left.is_zero() {
            return Ok(None);
        }
        let mut waited: Vec<PollFd<'_>> = self
            .all()
            .map(|socket| PollFd::new(socket.as_fd(), PollFlags::POLLIN))
            .collect();
        match poll(&mut waited, signals::milliseconds(left)) {
            Ok(_) | Err(Errno::EINTR) => {}
            Err(error) => {
                return Err(Failure::File {
                    path: None,
                    error: error.into(),
                });
            }
        }
        let mut found = Vec::new();
        let mut packet = [0; 512];
        for socket in self.all() {
            // The next round of the wait takes what comes after this one.
            match socket.recv_from(&mut packet) {
                Ok((length, from)) => {
                    let tag = pong_tag(packet.get(..length).unwrap_or_default());
                    found.push((from.ip(), tag));
                }
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {}
                Err(error) => return Err(Failure::File { path: None, error }),
            }
        }
        Ok(Some(found))
    }
}

fn text(targets: &BTreeMap<String, Target>, answered: &[bool]) -> String {
    const UP: &str = "bmc_reachability_up";
    const LAST: &str = "bmc_reachability_last_success_timestamp_seconds";
    let mut out = vec![
        format!("# HELP {UP} Whether the BMC answered an RMCP presence ping."),
        format!("# TYPE {UP} gauge"),
    ];
    for ((host, target), answered) in targets.iter().zip(answered) {
        let labels = [("target", host.as_str()), ("address", target.written())];
        out.push(line(UP, &labels, if *answered { "1" } else { "0" }));
    }
    out.push(format!("# HELP {LAST} When the BMCs were pinged."));
    out.push(format!("# TYPE {LAST} gauge"));
    let now = time::seconds_now().to_string();
    out.push(line::<&str, &str>(LAST, &[], &now));
    out.join("\n") + "\n"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_ping_is_ipmitools_and_only_a_pong_has_a_tag() {
        let sent = ping(7);
        assert_eq!(sent, [0x06, 0, 0xff, 0x06, 0, 0, 0x11, 0xbe, 0x80, 7, 0, 0]);
        assert_eq!(pong_tag(&sent), None);
        // As a healthy BMC sent it, its number in the other byte order.
        let answer = [0x06, 0, 0xff, 0x06, 0xbe, 0x11, 0, 0, 0x40, 1, 0, 0x10, 0];
        assert_eq!(pong_tag(&answer), Some(1));
        assert_eq!(pong_tag(&answer[..11]), None);
    }
}
