//! What a loaded nftables table says, as `nft -j` prints it.

use std::collections::{BTreeMap, BTreeSet};
use std::net::IpAddr;

use ct_text::Json;
use ct_text::number::parse_int;

use crate::host::name_of;
use crate::networks::{Network, address};

const AUDIT: &str = "audit_";
/// The users the policy refuses now, a set per reason (an element a user with its count, gone
/// 10 minutes after their last rejection), and the new-connection buckets (an element a user and
/// a destination, for 10 minutes).
const REJECTED: &str = "rejected_by_";
const BUCKETS: [&str; 2] = ["connection_user4", "connection_user6"];

/// A user as nft prints a uid: a number, or the name it resolved.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum User {
    Number(i64),
    Name(String),
}

impl User {
    fn read(value: &Json) -> Option<Self> {
        match value {
            Json::Int(uid) => Some(User::Number(*uid)),
            Json::Str(name) => Some(User::Name(name.clone())),
            _ => None,
        }
    }

    pub(super) fn name(&self) -> String {
        match self {
            User::Number(uid) => name_of(*uid),
            User::Name(name) => name.clone(),
        }
    }

    fn as_printed(&self) -> String {
        match self {
            User::Number(uid) => uid.to_string(),
            User::Name(name) => name.clone(),
        }
    }
}

/// What the audit mode counted: a user's packets of a protocol to a port, 0 for a protocol
/// without ports.
#[derive(Debug, Clone)]
pub(super) struct Audited {
    pub(super) user: User,
    pub(super) protocol: String,
    pub(super) port: i64,
    pub(super) packets: i64,
}

/// Ports or addresses from the first to the last.
#[derive(Debug, Clone, Copy)]
enum Range {
    Ports(i64, i64),
    Addresses(Network),
}

#[derive(Debug, Clone, Default)]
pub(super) struct Policy {
    pub(super) counters: BTreeMap<String, i64>,
    /// Whether it filters what comes in.
    pub(super) is_inbound: bool,
    sets: BTreeMap<String, Vec<Range>>,
    pub(super) audit: BTreeMap<String, Vec<Audited>>,
    pub(super) rejected: BTreeMap<String, Vec<(User, i64)>>,
    pub(super) destinations: BTreeMap<User, u64>,
    /// The cgroups whose sockets the cluster's hosts alone reach.
    pub(super) cluster_only: BTreeSet<String>,
}

/// An element's value and its own fields.
fn element(own: &Json) -> (&Json, &Json) {
    match own.find("elem") {
        Some(inner) if inner.as_map().is_some_and(|inner| !inner.is_empty()) => {
            (inner.get("val"), inner)
        }
        _ => (own, &Json::Null),
    }
}

fn packets(fields: &Json) -> i64 {
    fields.get("counter").get("packets").as_int().unwrap_or(0)
}

/// The elements of a set, each as a range: a single value, a prefix and a range alike. An
/// interval set with auto-merge prints adjacent networks as one address range.
fn ranges(elements: &[Json]) -> Vec<Range> {
    elements.iter().filter_map(range).collect()
}

fn range(own: &Json) -> Option<Range> {
    if own.find("elem").is_some() {
        return range(own.get("elem").get("val"));
    }
    if let [low, high] = own.get("range").items() {
        return match (low, high) {
            (Json::Int(low), Json::Int(high)) => Some(Range::Ports(*low, *high)),
            (Json::Str(low), Json::Str(high)) => Some(Range::Addresses(Network {
                first: address(low)?,
                last: address(high)?,
            })),
            _ => None,
        };
    }
    let prefix = own.get("prefix");
    let network = match own {
        Json::Int(port) => return Some(Range::Ports(*port, *port)),
        Json::Str(text) => Network::read(text),
        _ => Network::read(&format!(
            "{}/{}",
            prefix.get("addr").text(),
            prefix.get("len").as_int()?
        )),
    };
    network.map(Range::Addresses)
}

fn audited(elements: &[Json]) -> Vec<Audited> {
    let mut rows: Vec<Audited> = elements
        .iter()
        .filter_map(|own| {
            let own = own.get("elem");
            let [user, protocol, port] = own.get("val").get("concat").items() else {
                return None;
            };
            Some(Audited {
                user: User::read(user)?,
                protocol: match protocol {
                    Json::Str(name) => name.clone(),
                    other => other.repr(),
                },
                port: match port {
                    Json::Str(port) => parse_int(port)?,
                    port => port.as_int()?,
                },
                packets: packets(own),
            })
        })
        .collect();
    rows.sort_by_key(|row| (row.user.as_printed(), row.protocol.clone(), row.port));
    rows
}

/// The cgroups whose sockets a rule keeps to the cluster's hosts: those a socket cgroupv2 match
/// names in a rule that drops the rest. The path is the cgroup's from /sys/fs/cgroup, one name
/// at level 1; nft -j (1.0.9) prints no level.
fn cluster_only(rule: &Json) -> impl Iterator<Item = String> {
    let expressions = rule.get("expr").items();
    let drops = expressions.iter().any(|own| own.find("drop").is_some());

    expressions.iter().filter(move |_| drops).filter_map(|own| {
        let own = own.get("match");
        let socket = own.dig(&["left", "socket", "key"]).as_str() == Some("cgroupv2");
        let name = own.get("right").as_str()?.trim_matches('/');
        let is = socket && own.get("op").as_str() == Some("==") && !name.contains('/');
        is.then(|| name.to_owned())
    })
}

impl Policy {
    pub(super) fn read(table: &Json) -> Self {
        let mut policy = Policy::default();
        for item in table.get("nftables").items() {
            if let Some(rule) = item.find("rule") {
                policy.cluster_only.extend(cluster_only(rule));
            } else if let Some(counter) = item.find("counter") {
                let packets = counter.get("packets").as_int().unwrap_or(0);
                let name = counter.get("name").text().to_owned();
                policy.counters.insert(name, packets);
            } else if item.get("chain").get("hook").as_str() == Some("input") {
                policy.is_inbound = true;
            } else if let Some(set) = item.find("set") {
                policy.add(set);
            }
        }
        policy
    }

    fn add(&mut self, set: &Json) {
        let (name, elements) = (set.get("name").text(), set.get("elem").items());
        if let Some(reason) = name.strip_prefix(AUDIT) {
            self.audit.insert(reason.to_owned(), audited(elements));
        } else if let Some(reason) = name.strip_prefix(REJECTED) {
            let users = elements.iter().map(element);
            let users = users.filter_map(|(user, own)| Some((User::read(user)?, packets(own))));
            self.rejected.insert(reason.to_owned(), users.collect());
        } else if BUCKETS.contains(&name) {
            for (value, _) in elements.iter().map(element) {
                if let Some(user) = value.get("concat").items().first().and_then(User::read) {
                    *self.destinations.entry(user).or_default() += 1;
                }
            }
        } else if !matches!(set.get("type"), Json::List(_)) {
            // A set keyed by a concatenation holds tuples, no address or port range: none is
            // read as one.
            self.sets.insert(name.to_owned(), ranges(elements));
        }
    }

    pub(super) fn has_port(&self, set: &str, port: i64) -> bool {
        self.of(set).iter().any(|own| match own {
            Range::Ports(low, high) => (*low..=*high).contains(&port),
            Range::Addresses(_) => false,
        })
    }

    pub(super) fn has_address(&self, set: &str, address: IpAddr) -> bool {
        self.of(set).iter().any(|own| match own {
            Range::Addresses(network) => network.holds(address),
            Range::Ports(..) => false,
        })
    }

    fn of(&self, set: &str) -> &[Range] {
        self.sets.get(set).map(Vec::as_slice).unwrap_or_default()
    }
}
