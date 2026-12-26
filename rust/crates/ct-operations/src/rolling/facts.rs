//! Whether a node has anything to update: what its own measurement says, read from Prometheus.

use std::collections::{BTreeMap, HashMap};
use std::time::Duration;

use ct_prom::api::{At, Prometheus, host_of, value};

const TIMEOUT: Duration = Duration::from_secs(30);
/// Seconds after which a measurement says nothing of today: a node measures daily, at every boot
/// and after every run of its package manager.
const FRESH: f64 = 2.0 * 86400.0;
const DAY: f64 = 86400.0;

/// A figure a node gives of its updates (`roles/os_updates`), by its short name's order.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum Fact {
    /// Whether its package manager could plan the upgrade.
    Planned,
    /// When its package lists were last refreshed: the plan is made from them.
    Lists,
    /// Seconds after which it declares them to say nothing.
    ListsAge,
    Measured,
    /// The packages a full upgrade would install.
    Pending,
    /// Whether a reboot is asked for.
    Reboot,
}

impl Fact {
    /// Each with its short name and its metric.
    const ALL: [(Fact, &str, &str); 6] = [
        (Fact::Planned, "apt_ok", "os_updates_apt_ok"),
        (
            Fact::Lists,
            "lists",
            "os_updates_lists_last_success_timestamp_seconds",
        ),
        (
            Fact::ListsAge,
            "lists_max_age",
            "os_updates_lists_max_age_seconds",
        ),
        (
            Fact::Measured,
            "measured",
            "os_updates_metrics_timestamp_seconds",
        ),
        (Fact::Pending, "pending", "os_updates_pending_packages"),
        (Fact::Reboot, "reboot", "os_updates_reboot_required"),
    ];

    /// The worse of two values, for a host two targets report.
    fn worse(self, one: f64, other: f64) -> f64 {
        match self {
            Fact::Pending | Fact::Reboot => one.max(other),
            Fact::Planned | Fact::Lists | Fact::ListsAge | Fact::Measured => one.min(other),
        }
    }
}

/// The image a node boots, as its Warewulf server has it (label node).
const IMAGE: &str = "warewulf_node_image_info";
/// The nodes that run an earlier build of theirs (`roles/prometheus` rules/os-updates.yml).
const BEHIND: &str = "deepops:node_image_behind:info";
/// That a node says which packages it runs, without which nobody knows whether it is behind.
const REPORTS: &str = "os_updates_packages_digest_info";

/// What a node's measurement says.
#[derive(Debug, Default)]
pub(super) struct Measured {
    facts: BTreeMap<Fact, f64>,
    /// The image it boots: it is upgraded in that, never by its reboot program.
    image: String,
    behind: bool,
    reports: bool,
}

/// What is known of the nodes' updates.
pub(super) enum Known {
    Nothing { why: String },
    Hosts(HashMap<String, Measured>),
}

/// Whether a node is to be updated, with why.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Verdict {
    Updates(String),
    /// Nothing to do.
    Level(String),
}

/// Asks Prometheus once for every host's figures.
pub(super) fn read(url: &str) -> Known {
    if url.is_empty() {
        let why = "no Prometheus set".to_owned();
        return Known::Nothing { why };
    }
    // The metrics in the order the program always asked for them.
    let names = [
        Fact::Pending,
        Fact::Reboot,
        Fact::Planned,
        Fact::Measured,
        Fact::Lists,
        Fact::ListsAge,
    ];
    let metric = |fact| Fact::ALL.iter().find(|(own, ..)| *own == fact);
    let names: Vec<&str> = names
        .into_iter()
        .filter_map(metric)
        .map(|(.., metric)| *metric)
        .chain([IMAGE, BEHIND, REPORTS])
        .collect();
    let query = format!("{{__name__=~\"{}\", kind=~\"all|\"}}", names.join("|"));
    let rows = match Prometheus::new(url, TIMEOUT, "").query(&query, At::Now) {
        Ok(rows) => rows,
        Err(error) => {
            let why = error.to_string();
            return Known::Nothing { why };
        }
    };
    let mut hosts: HashMap<String, Measured> = HashMap::new();
    for row in rows {
        let metric = row.get("metric");
        let name = metric.get("__name__").text();
        if name == IMAGE {
            // Its server says it, about the node.
            let node = metric.get("node").text().to_owned();
            metric
                .get("image")
                .text()
                .clone_into(&mut hosts.entry(node).or_default().image);
            continue;
        }
        let host = hosts.entry(host_of(metric).to_owned()).or_default();
        match name {
            BEHIND => host.behind = true,
            REPORTS => host.reports = true,
            _ => {}
        }
        let fact = Fact::ALL.iter().find(|(.., own)| *own == name);
        if let (Some((fact, ..)), Some(value)) = (fact, value(&row).filter(|n| !n.is_nan())) {
            host.facts
                .entry(*fact)
                .and_modify(|own| *own = fact.worse(*own, value))
                .or_insert(value);
        }
    }
    Known::Hosts(hosts)
}

impl Known {
    /// Only a fresh, whole measurement of no package and no reboot, from package lists within
    /// their declared age, is "nothing to do"; of a node that boots an image, that it runs its
    /// last build.
    pub(super) fn judge(&self, node: &str, now: f64) -> Verdict {
        let unknown =
            |why: &str| Verdict::Updates(format!("its updates unknown ({why}): taken as pending"));
        let none = Measured::default();
        let host = match self {
            Known::Nothing { why } => return unknown(why),
            Known::Hosts(hosts) => hosts.get(node).unwrap_or(&none),
        };
        let image = &host.image;
        if !image.is_empty() {
            return if !host.reports {
                Verdict::Updates(format!(
                    "which build of its image {image} it runs is unknown: taken as pending"
                ))
            } else if host.behind {
                Verdict::Updates(format!("an earlier build of its image {image}"))
            } else {
                Verdict::Level(format!("it runs the last build of its image {image}"))
            };
        }
        let facts = &host.facts;
        let missing: Vec<&str> = Fact::ALL
            .iter()
            .filter(|(fact, ..)| !facts.contains_key(fact))
            .map(|(_, name, _)| *name)
            .collect();
        if !missing.is_empty() {
            return unknown(&format!("no {} in Prometheus", missing.join(", ")));
        }
        let fact = |fact: Fact| facts.get(&fact).copied().unwrap_or(f64::NAN);
        #[expect(clippy::float_cmp, reason = "the metric is 1 or 0")]
        if fact(Fact::Planned) != 1.0 {
            return unknown("its package manager could not plan the upgrade");
        }
        let days = |seconds: f64| format!("{:.0}", seconds / DAY);
        let age = now - fact(Fact::Measured);
        if age > FRESH {
            return unknown(&format!("measured {} days ago", days(age)));
        }
        if fact(Fact::Lists) == 0.0 {
            return unknown("no refresh of its package lists on record");
        }
        let (age, most) = (now - fact(Fact::Lists), fact(Fact::ListsAge));
        if age > most {
            return unknown(&format!(
                "package lists last refreshed {} days ago, over the declared {}",
                days(age),
                days(most)
            ));
        }
        let pending = fact(Fact::Pending);
        let mut todo = Vec::new();
        if pending > 0.0 {
            todo.push(format!("{pending:.0} packages pending"));
        }
        if fact(Fact::Reboot) > 0.0 {
            todo.push("a reboot asked for".to_owned());
        }
        if todo.is_empty() {
            Verdict::Level("no package pending, no reboot asked for".to_owned())
        } else {
            Verdict::Updates(todo.join(", "))
        }
    }
}
