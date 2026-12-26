//! The site facts, from the one file the `cluster_tools_lib` role renders, and the order the
//! site lists its hosts, accounts and `QoS` in.

use std::env;
use std::io::ErrorKind;
use std::sync::Once;

use ct_sys::output;
use ct_text::Json;
use ct_text::text::{Part, natural};

use crate::config::{self, Error};

const PATH: &str = "/etc/cluster-tools/cluster.json";
/// The variable that names another file of facts: a test's, or the judge's.
const PATH_ENV: &str = "CLUSTER_TOOLS_SITE";

/// A cluster's facts, for what a command shows; a fact with no value is absent. What a program
/// acts by is read strictly instead ([`crate::people::Services`]).
#[derive(Debug, Clone, Default)]
pub struct Site {
    facts: Json,
    hosts: Vec<String>,
}

/// Where this host's facts are.
pub fn path() -> String {
    env::var(PATH_ENV).unwrap_or_else(|_| PATH.to_owned())
}

impl Site {
    /// The facts of this host; none where the file is absent, and none, which is said once, where
    /// it is damaged or cannot be read.
    pub fn load() -> Self {
        Site::read(&path())
    }

    fn read(path: &str) -> Self {
        static SAID: Once = Once::new();
        match config::read(path) {
            Ok(facts) => Site::new(Json::Map(facts)),
            Err(Error::Unread { error, .. }) if error.kind() == ErrorKind::NotFound => {
                Site::default()
            }
            Err(error) => {
                SAID.call_once(|| {
                    output::say(&format!("site facts: {error}; going on without them"));
                });
                Site::default()
            }
        }
    }

    pub fn new(facts: Json) -> Self {
        let hosts = facts
            .get("hosts")
            .items()
            .iter()
            .map(|host| host.text().to_owned())
            .collect();
        Site { facts, hosts }
    }

    pub fn get(&self, fact: &str) -> &Json {
        self.facts.get(fact)
    }

    /// The value of a fact, None where the file has no such fact at all.
    pub fn find(&self, fact: &str) -> Option<&Json> {
        self.facts.find(fact)
    }

    /// A sort key that lists hosts in the site's order (its failover order, then the
    /// inventory's), one it does not name after them.
    pub fn host_key(&self, name: &str) -> Place {
        place(name, &self.hosts)
    }
}

/// Where a name stands: at its place in the site's order, or after it in natural order.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub enum Place {
    Listed(usize),
    After(Vec<Part>),
}

/// The place of a name in an order.
pub fn place(name: &str, order: &[String]) -> Place {
    order
        .iter()
        .position(|listed| listed == name)
        .map_or_else(|| Place::After(natural(name)), Place::Listed)
}

/// The names a cluster goes by, from its system ID and its title (`<Org> cluster`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Names {
    /// `<org>-cluster`: its repositories, its Slack app, its alerts' label.
    pub name: String,
    pub title: String,
    pub title_ko: String,
    /// The title of its user docs.
    pub guide: String,
}

/// The names from `cluster_info`; None for a cluster that names itself nowhere, an error in
/// words where they break the scheme.
pub fn names(name: &str, title: &str) -> Result<Option<Names>, String> {
    use ct_text::text::repr;
    if title.is_empty() {
        if name.is_empty() {
            return Ok(None);
        }
        return Err(format!(
            "cluster_info.name {} without a title: set title to '<Org> cluster'",
            repr(name)
        ));
    }
    let org = title.strip_suffix(" cluster").unwrap_or_default();
    let shaped = org.starts_with(|c: char| c.is_ascii_alphanumeric())
        && org.chars().all(|c| c.is_ascii_alphanumeric() || c == '-');
    if !shaped {
        return Err(format!(
            "cluster_info.title {} is not '<Org> cluster' (e.g. 'Lab cluster')",
            repr(title)
        ));
    }
    let own = format!("{}-cluster", org.to_lowercase());
    if !name.is_empty() && name != own {
        return Err(format!(
            "cluster_info.name {} is not {own}, the title's system ID",
            repr(name)
        ));
    }
    let title_ko = format!("{org} 클러스터");
    Ok(Some(Names {
        name: own,
        title: title.to_owned(),
        guide: format!("{title_ko} 사용 가이드"),
        title_ko,
    }))
}
