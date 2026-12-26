//! `neighbour-metrics`: this host's neighbour table, for `node_exporter`.
//!
//! On a segment the cluster shares with others, a machine can take an address of the cluster's
//! range, or a cluster host's. This reports a neighbour that is no inventory host, a host's
//! address at another MAC than declared, and a recent neighbour whose network is another
//! interface's (the host answered ARP across interfaces). Only what the kernel knows now: an
//! entry it reaches, or one confirmed or updated lately, since a stale one stays in the table
//! for as long as nothing needs its place.

use std::collections::{BTreeMap, BTreeSet};
use std::net::IpAddr;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_prom::textfile::line;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, time};
use ct_text::Json;
use ct_text::json::{self, Map};
use ct_text::number::parse_int;
use ct_text::text::repr;

use crate::ask;
use crate::metric_head;
use crate::networks::{self, Network};
use crate::settings::{Settings, wrong};

const NAME: &str = "neighbour-metrics";
const TIMEOUT: Duration = Duration::from_secs(10);
const KEYS: Keys<'_> = Keys {
    needed: &[
        ("networks", Kind::List),
        ("hosts", Kind::Map),
        ("recent_seconds", Kind::Whole),
    ],
    optional: &[],
    retired: &[],
};

#[derive(Debug)]
struct Config {
    networks: Vec<Network>,
    /// The declared MAC of each host's address, "" for none.
    hosts: BTreeMap<String, String>,
    /// How young an entry counts as recent.
    recent: i64,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(path, KEYS)?;
        let settings = Settings::new(path, &config);
        let wrong = |what| wrong(path, what);
        let networks = settings.items("networks")?;
        let networks = networks.iter().map(|own| {
            let network = own.as_str().and_then(Network::read);
            network.ok_or_else(|| wrong(format!("networks: {} is not a network", own.repr())))
        });
        let networks = networks.collect::<Result<_, _>>()?;
        let hosts = config.get("hosts").and_then(Json::as_map).map(Map::iter);
        let hosts = hosts.into_iter().flatten().map(|(own, mac)| {
            let Some(address) = networks::shown(own) else {
                return Err(wrong(format!("hosts: {} is not an address", repr(own))));
            };
            match mac {
                Json::Str(mac) => Ok((address, mac.to_lowercase())),
                Json::Null => Ok((address, String::new())),
                other => Err(wrong(format!("hosts: {} is not a MAC", other.repr()))),
            }
        });
        Ok(Config {
            networks,
            hosts: hosts.collect::<Result<_, _>>()?,
            recent: settings.whole("recent_seconds")?.unwrap_or(i64::MAX),
        })
    }
}

fn seconds(entry: &Json, age: &str) -> Option<i64> {
    match entry.get(age) {
        Json::Str(text) => parse_int(text),
        value => value.as_int(),
    }
}

/// Whether an entry says what is there now, by its state or its youngest time.
fn is_current(entry: &Json, recent: i64) -> bool {
    let stale = entry
        .get("state")
        .items()
        .iter()
        .any(|state| state.as_str() == Some("STALE"));
    let ages = ["confirmed", "updated"].map(|age| seconds(entry, age));
    !stale
        || ages
            .into_iter()
            .flatten()
            .min()
            .is_some_and(|age| age <= recent)
}

/// The networks of each interface of this host, link-local and host routes aside.
fn local_networks(links: &Json) -> BTreeMap<&str, Vec<Network>> {
    let mut out: BTreeMap<&str, Vec<Network>> = BTreeMap::new();
    for link in links.items() {
        for info in link.get("addr_info").items() {
            if info.get("scope").as_str() == Some("host") {
                continue;
            }
            let prefix = info.get("prefixlen").as_int().unwrap_or(-1);
            let network = Network::read(&format!("{}/{prefix}", info.get("local").text()));
            let routed = network.filter(|own| !own.is_link_local() && !own.is_one_address());
            if let Some(network) = routed {
                out.entry(link.get("ifname").text())
                    .or_default()
                    .push(network);
            }
        }
    }
    out
}

fn within(address: IpAddr, networks: &[Network]) -> bool {
    networks.iter().any(|network| network.holds(address))
}

/// A series' labels after its interface and address, in the order they are written.
type Row = Vec<(&'static str, String)>;

fn textfile(config: &Config, neighbours: &Json, links: &Json, now: i64) -> String {
    let local = local_networks(links);
    let (mut unknown, mut mismatch, mut off) = (BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
    for entry in neighbours.items() {
        let mut states = entry.get("state").items().iter().filter_map(Json::as_str);
        let without_mac = states.any(|state| matches!(state, "FAILED" | "INCOMPLETE"));
        let (Some(mac), false) = (entry.find("lladdr"), without_mac) else {
            continue;
        };
        let own = entry.get("dst").text();
        let (Some(address), Some(text)) = (networks::address(own), networks::shown(own)) else {
            continue;
        };
        let (interface, mac) = (entry.get("dev").text(), mac.text().to_lowercase());
        let row = |more: &[(&'static str, &str)]| -> Row {
            let own = [("interface", interface), ("address", text.as_str())];
            let all = own.iter().chain(more);
            all.map(|(key, value)| (*key, (*value).to_owned()))
                .collect()
        };
        if within(address, &config.networks) && is_current(entry, config.recent) {
            match config.hosts.get(&text) {
                None => {
                    unknown.insert(row(&[("mac", &mac)]));
                }
                Some(declared) if !declared.is_empty() && *declared != mac => {
                    mismatch.insert(row(&[("mac", &mac), ("declared_mac", declared)]));
                }
                Some(_) => {}
            }
        }
        let recent = seconds(entry, "updated").is_some_and(|age| age <= config.recent);
        let own = local.get(interface).map(Vec::as_slice).unwrap_or_default();
        if recent && !within(address, own) {
            let mut others = local.iter().filter(|(name, _)| **name != interface);
            if let Some((owner, _)) = others.find(|(_, networks)| within(address, networks)) {
                off.insert(row(&[("network_interface", owner)]));
            }
        }
    }
    let mut out = String::new();
    for (name, rows, help) in [
        (
            "ingress_policy_neighbour_unknown",
            unknown,
            "A neighbour inside the cluster's networks that is no inventory host.",
        ),
        (
            "ingress_policy_neighbour_mac_mismatch",
            mismatch,
            "An inventory host's address seen with another MAC than declared.",
        ),
        (
            "ingress_policy_neighbour_off_interface",
            off,
            "A recent neighbour whose network is another interface's.",
        ),
    ] {
        out += &metric_head(name, "gauge", help);
        for row in rows {
            out += &(line(name, &row, "1") + "\n");
        }
    }
    let name = "ingress_policy_neighbours_last_success_timestamp_seconds";
    let help = "When the neighbour table was read.";
    out += &metric_head(name, "gauge", help);
    out + &line::<&str, &str>(name, &[], &now.to_string()) + "\n"
}

fn ip(arguments: &[&str]) -> Result<Json, Failure> {
    let argv: Vec<&str> = ["ip", "-j"].iter().chain(arguments).copied().collect();
    let answer = ask::answer(&argv, TIMEOUT).map_err(ask::failure)?;
    let answer = if answer.is_empty() { "[]" } else { &answer };
    json::parse(answer).map_err(|error| Failure::NoAnswer(format!("ip: {error}")))
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let [config, path] = arguments else {
        return usage();
    };
    if arguments.iter().any(|word| word.starts_with('-')) {
        return usage();
    }
    run_main(NAME, || {
        let config = Config::load(config)?;
        let neighbours = ip(&["-s", "neigh", "show"])?;
        let links = ip(&["addr", "show"])?;
        let text = textfile(&config, &neighbours, &links, time::seconds_now());
        files::write_atomic(Path::new(path), &text, 0o644)?;
        Ok(OK)
    })
}

fn usage() -> ExitCode {
    output::say("usage: neighbour-metrics CONFIG.json PATH  (a node_exporter textfile)");
    ExitCode::from(CANNOT_RUN)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings::refused;

    #[test]
    fn a_config_of_the_wrong_shape_is_refused() {
        for (networks, hosts, recent, said) in [
            ("[10]", "{}", "1", "networks: 10 is not a network"),
            (
                r#"["10.0.0.0/8"]"#,
                r#"{"x": ""}"#,
                "1",
                "hosts: 'x' is not an address",
            ),
            ("[]", r#"{"10.0.0.1": 5}"#, "1", "hosts: 5 is not a MAC"),
            (
                "[]",
                r#"["10.0.0.1"]"#,
                "1",
                "hosts is missing or not a dict",
            ),
            (
                "[]",
                "{}",
                r#""1""#,
                "recent_seconds is missing or not a int",
            ),
        ] {
            let text = format!(
                r#"{{"networks": {networks}, "hosts": {hosts}, "recent_seconds": {recent}}}"#
            );
            assert_eq!(refused(&text, Config::load), format!("CONFIG: {said}"));
        }
    }
}
