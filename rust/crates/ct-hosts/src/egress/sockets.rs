//! The sockets users listen on, and who reaches them.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::net::IpAddr;
use std::path::Path;
use std::sync::LazyLock;

use ct_sys::procfs;
use ct_text::Json;
use ct_text::text::words;
use regex::Regex;

use super::policy::{Policy, User};
use super::tunnels::Person;
use super::{Config, Lines, rows, top_cgroup};
use crate::networks::{self, Network, unmapped};
use crate::{fixed, host};

const LISTENS: &str = "0A";
const UNCONNECTED: &str = "07";
/// The bridges of container engines: their addresses exist on the host alone.
static BRIDGES: LazyLock<Regex> = LazyLock::new(|| {
    fixed(r"^(?:docker[0-9]+|br-[0-9a-f]{12}|podman[0-9]+|cni[0-9-]+|virbr[0-9]+)$")
});

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Protocol {
    Tcp,
    Udp,
}

impl Protocol {
    fn name(self) -> &'static str {
        match self {
            Protocol::Tcp => "tcp",
            Protocol::Udp => "udp",
        }
    }
}

#[derive(Debug, Clone)]
struct Socket {
    protocol: Protocol,
    address: IpAddr,
    port: i64,
    uid: i64,
    inode: String,
}

/// An address as /proc/net/{tcp,udp}{,6} prints it: 32-bit words in the host's order.
fn decoded(text: &str) -> Option<IpAddr> {
    let words: Vec<u32> = text
        .as_bytes()
        .chunks(8)
        .map(|word| u32::from_str_radix(std::str::from_utf8(word).ok()?, 16).ok())
        .collect::<Option<_>>()?;
    let bytes: Vec<u8> = words.into_iter().flat_map(u32::to_ne_bytes).collect();
    <[u8; 4]>::try_from(bytes.as_slice())
        .map(IpAddr::from)
        .or_else(|_| <[u8; 16]>::try_from(bytes.as_slice()).map(IpAddr::from))
        .ok()
}

fn port(text: &str) -> Option<i64> {
    i64::from_str_radix(text, 16).ok()
}

/// The ports a client's socket gets: a UDP socket on one is a client's, not a server's.
fn ephemeral(proc_root: &Path) -> (i64, i64) {
    let text = procfs::read(&proc_root.join("sys/net/ipv4/ip_local_port_range"));
    let text = text.unwrap_or_default();
    match words(&text).as_slice() {
        [low, high] => low.parse().ok().zip(high.parse().ok()),
        _ => None,
    }
    .unwrap_or((32768, 60999))
}

/// The listening sockets of a protocol.
fn listening(proc_root: &Path, protocol: Protocol) -> Vec<Socket> {
    let client = ephemeral(proc_root);
    let mut found = Vec::new();
    for suffix in ["", "6"] {
        // A host without IPv6 has no such table.
        let table = proc_root
            .join("net")
            .join(format!("{}{suffix}", protocol.name()));
        let text = procfs::read(&table).unwrap_or_default();
        let sockets = rows(&text).into_iter().filter_map(|row| {
            let fields = words(row);
            let [_, local, remote, state, _, _, _, uid, _, inode, ..] = fields.as_slice() else {
                return None;
            };
            let (address, own) = local.split_once(':')?;
            let own = port(own)?;
            let serves = match protocol {
                Protocol::Tcp => *state == LISTENS,
                Protocol::Udp => {
                    let connected = port(remote.split_once(':')?.1)? != 0;
                    *state == UNCONNECTED && !connected && !(client.0..=client.1).contains(&own)
                }
            };
            serves.then_some(Socket {
                protocol,
                address: decoded(address)?,
                port: own,
                uid: uid.parse().ok()?,
                inode: (*inode).to_owned(),
            })
        });
        found.extend(sockets);
    }
    found
}

/// The program that holds each of the sockets, and its top cgroup: of several, the lowest pid's.
fn owners(
    proc_root: &Path,
    people: &BTreeMap<u32, Person>,
    inodes: &HashSet<&str>,
) -> HashMap<String, (String, String)> {
    let mut owners = HashMap::new();
    for &pid in people.keys() {
        let own = proc_root.join(pid.to_string());
        // Gone meanwhile, or not ours to see.
        let Ok(descriptors) = fs::read_dir(own.join("fd")) else {
            continue;
        };
        let comm = procfs::comm(proc_root, pid);
        let cgroup = host::of(proc_root, pid, "cgroup").unwrap_or_default();
        for descriptor in descriptors.filter_map(Result::ok) {
            let target = procfs::link(&descriptor.path()).unwrap_or_default();
            let inode = target
                .strip_prefix("socket:[")
                .and_then(|rest| rest.strip_suffix(']'));
            if let Some(inode) = inode.filter(|inode| inodes.contains(inode)) {
                let owner = || (comm.clone(), top_cgroup(&cgroup).to_owned());
                owners.entry(inode.to_owned()).or_insert_with(owner);
            }
        }
    }
    owners
}

/// The host's addresses outside the cluster's own networks, from what `ip -j addr` prints; None
/// where no network is named: any address may be one.
pub(super) fn outside_addresses(links: &Json, inside: &[Network]) -> Option<Vec<IpAddr>> {
    if inside.is_empty() {
        return None;
    }
    let own = |link: &&Json| !BRIDGES.is_match(link.get("ifname").text());
    let addresses = links
        .items()
        .iter()
        .filter(own)
        .flat_map(|link| link.get("addr_info").items());
    let found = addresses
        .filter(|info| info.get("scope").as_str() == Some("global"))
        .filter_map(|info| networks::address(info.get("local").text()))
        .filter(|address| !inside.iter().any(|network| network.holds(*address)));
    Some(found.collect())
}

/// Whether a socket on an address answers on one of the outside ones. One on the IPv6 wildcard
/// takes IPv4 as well.
fn is_reached(address: IpAddr, outside: Option<&[IpAddr]>) -> bool {
    let Some(outside) = outside else {
        return true;
    };
    if address.is_unspecified() {
        return outside.iter().any(|own| address.is_ipv6() || own.is_ipv4());
    }
    outside.contains(&unmapped(address))
}

/// Whether a socket is reached from outside the cluster: not where the host has no address
/// there that it answers on, nor where the inbound filter keeps the port, the internal address
/// or the process's cgroup to the cluster's hosts.
fn is_exposed(inbound: &Policy, socket: &Socket, cgroup: &str, outside: Option<&[IpAddr]>) -> bool {
    if !is_reached(socket.address, outside) {
        return false;
    }
    if !inbound.is_inbound {
        return true;
    }
    if !cgroup.is_empty() && inbound.cluster_only.contains(cgroup) {
        return false;
    }
    let internal = if socket.address.is_ipv4() {
        "internal4"
    } else {
        "internal6"
    };
    if !socket.address.is_unspecified() && inbound.has_address(internal, socket.address) {
        return false;
    }
    inbound.has_port(&format!("inbound_{}", socket.protocol.name()), socket.port)
}

/// One series for each socket of a user that listens on more than the loopback.
pub(super) fn report(
    config: &Config,
    inbound: &Policy,
    outside: Option<&[IpAddr]>,
    people: &BTreeMap<u32, Person>,
    proc_root: &Path,
    out: &mut Lines,
) {
    let mut sockets: Vec<(String, Socket)> = [Protocol::Tcp, Protocol::Udp]
        .into_iter()
        .flat_map(|protocol| listening(proc_root, protocol))
        .filter(|socket| config.is_user(socket.uid) && !unmapped(socket.address).is_loopback())
        .map(|socket| (socket.address.to_string(), socket))
        .collect();
    sockets.sort_by(|(text, a), (other, b)| {
        let key = |text, own: &Socket| (own.protocol.name(), text, own.port, own.uid);
        key(text.as_str(), a).cmp(&key(other.as_str(), b))
    });
    let inodes = sockets
        .iter()
        .map(|(_, socket)| socket.inode.as_str())
        .collect();
    let owners = owners(proc_root, people, &inodes);
    let name = "egress_policy_user_listener";
    out.head(
        name,
        "gauge",
        "1 per non-loopback listening socket of a user.",
    );
    let mut seen = BTreeSet::new();
    for (address, socket) in &sockets {
        let (process, cgroup) = owners.get(&socket.inode).cloned().unwrap_or_default();
        let labels = [
            ("proto", socket.protocol.name().to_owned()),
            ("address", address.clone()),
            ("port", socket.port.to_string()),
            ("user", User::Number(socket.uid).name()),
            ("process", process),
            (
                "exposed",
                is_exposed(inbound, socket, &cgroup, outside).to_string(),
            ),
        ];
        if seen.insert(labels.clone()) {
            let labels: Vec<(&str, &str)> = labels
                .iter()
                .map(|(key, own)| (*key, own.as_str()))
                .collect();
            out.put(name, &labels, 1);
        }
    }
}
