//! The containers a host's dockerd holds that deepops did not start, whose each is, and
//! removing a person's.
//!
//! Every container deepops starts has a label; any other runs outside Slurm, its limits and its
//! cleanup. Docker keeps no record of who made a container (everyone in its group speaks to one
//! root daemon), so its owner is the one person whose home holds its bind mounts, "" where they
//! name nobody or several people. A person's container a rule ends is stopped and removed as
//! `docker stop` and `docker rm` do, without -v: its volumes stay.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::sync::LazyLock;
use std::time::Duration;

use ct_site::enforcement::Mode;
use ct_site::people::People;
use ct_text::Json;
use ct_text::json;
use regex::Regex;

use crate::forbidden::{self, Item, Labels, Refusal};
use crate::unix_http::{self, Reply, Request};
use crate::{fixed, host};

pub(crate) const RULE: &str = "container-outside-slurm";
/// How long Docker gives a container to stop before it kills it (its own default), in seconds.
const STOP_GRACE: u64 = 10;
/// How long an answer may take: a list is the daemon's own memory, a stop its grace and the
/// kill after it, a removal its writable layer's files. They fit the start timeout of the unit
/// that runs every minute, with the rest of its run.
const LIST_TIMEOUT: Duration = Duration::from_secs(5);
const STOP_TIMEOUT: Duration = Duration::from_secs(STOP_GRACE + 5);
const REMOVE_TIMEOUT: Duration = Duration::from_secs(15);

/// A container's cgroup: docker-ID.scope by the systemd driver, docker/ID by cgroupfs.
static CGROUP: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"(?m)/docker[-/]([0-9a-f]{64})(?:\.scope)?(?:/|$)"));

/// The dockerd of a config.
#[derive(Debug, Clone)]
pub(crate) struct Docker {
    pub(crate) socket: String,
    /// The label of a container deepops started.
    pub(crate) label: String,
    pub(crate) mode: Mode,
}

/// What dockerd tells of a container.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Container {
    pub(crate) id: String,
    name: String,
    running: bool,
    /// When it was made, in seconds since 1970.
    created: f64,
    labels: Vec<String>,
    /// The host paths bind-mounted in it.
    binds: Vec<String>,
}

impl Container {
    fn read(value: &Json) -> Self {
        let id = value.get("Id").text().to_owned();
        let named = value.get("Names").items().first().and_then(Json::as_str);
        let name = named.map_or_else(|| id.chars().take(12).collect(), str::to_owned);
        let mounts = value.get("Mounts").items().iter();
        Container {
            name: name.trim_start_matches('/').to_owned(),
            running: value.get("State").as_str() == Some("running"),
            created: value.get("Created").as_float().unwrap_or_default(),
            labels: value
                .get("Labels")
                .as_map()
                .map(|labels| labels.keys().map(str::to_owned).collect())
                .unwrap_or_default(),
            binds: mounts
                .filter(|mount| mount.get("Type").as_str() == Some("bind"))
                .map(|mount| host::normal(mount.get("Source").text()))
                .collect(),
            id,
        }
    }

    fn is_outside(&self, label: &str) -> bool {
        !self.labels.iter().any(|own| own == label)
    }

    /// The one login whose home holds the bind mounts, "" when none of them is under a home or
    /// they are under the homes of several people.
    pub(crate) fn owner<'h>(&self, homes: &'h Homes) -> &'h str {
        let under = |source: &str, home: &str| {
            source
                .strip_prefix(home)
                .is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
        };
        let holds = |home: &str| self.binds.iter().any(|source| under(source, home));
        let found: BTreeSet<&str> = homes
            .iter()
            .filter(|(home, _)| holds(home))
            .map(|(_, login)| login.as_str())
            .collect();
        match found.first() {
            Some(login) if found.len() == 1 => login,
            _ => "",
        }
    }
}

/// People's homes, and the login of each.
pub(crate) type Homes = BTreeMap<String, String>;

/// Why dockerd's list cannot be had.
#[derive(Debug, thiserror::Error)]
pub(crate) enum Unlisted {
    #[error(transparent)]
    Socket(#[from] unix_http::Error),
    #[error("{0}")]
    Answer(String),
    #[error(transparent)]
    Json(#[from] json::Error),
}

fn request(
    method: &'static str,
    url: &str,
    timeout: Duration,
    socket: &str,
) -> Result<Reply, unix_http::Error> {
    let host = "localhost";
    let asked = Request {
        method,
        url,
        host,
        timeout,
    };
    unix_http::call(Path::new(socket), asked)
}

fn refused(socket: &str, status: i64) -> String {
    format!("{socket}: the Docker API answered {status}")
}

/// Every container the dockerd at a socket holds; None where no dockerd is there.
pub(crate) fn listed(socket: &str) -> Result<Option<Vec<Container>>, Unlisted> {
    if !Path::new(socket).exists() {
        return Ok(None);
    }
    let reply = request("GET", "/containers/json?all=1", LIST_TIMEOUT, socket)?;
    if reply.status != 200 {
        return Err(Unlisted::Answer(refused(socket, reply.status)));
    }
    let text = String::from_utf8(reply.body)
        .map_err(|error| Unlisted::Answer(error.utf8_error().to_string()))?;
    Ok(match json::parse(&text)? {
        Json::Null => None,
        list => Some(list.items().iter().map(Container::read).collect()),
    })
}

/// Stops a container: stopped (204), already so (304) or gone (404) is as good.
fn stop(socket: &str, id: &str) -> Result<(), Refusal> {
    let url = format!("/containers/{id}/stop?t={STOP_GRACE}");
    match request("POST", &url, STOP_TIMEOUT, socket)?.status {
        204 | 304 | 404 => Ok(()),
        status => Err(Refusal::Refused(refused(socket, status))),
    }
}

/// Removes a stopped container, its volumes kept (the Engine API's v is false unless asked).
fn remove(socket: &str, id: &str) -> Result<(), Refusal> {
    let url = format!("/containers/{id}");
    match request("DELETE", &url, REMOVE_TIMEOUT, socket)?.status {
        204 | 404 => Ok(()),
        status => Err(Refusal::Refused(refused(socket, status))),
    }
}

/// The id of the container a process is in, by its cgroup file; None in none of dockerd's.
pub(crate) fn holding(cgroup: &str) -> Option<&str> {
    CGROUP.captures(cgroup)?.get(1).map(|id| id.as_str())
}

/// The people whose homes hold a bind mount of the containers.
pub(crate) fn homes(containers: &[Container], people: &People) -> Homes {
    let mut above: BTreeSet<&str> = BTreeSet::new();
    for source in containers.iter().flat_map(|container| &container.binds) {
        let mut source = source.as_str();
        while source != host::parent(source) && above.insert(source) {
            source = host::parent(source);
        }
    }
    let owned = |path: &str| Some((path.to_owned(), people.home_owner(Path::new(path))?.name));
    above.into_iter().filter_map(owned).collect()
}

/// Stops and removes, on the mode, the containers a rule forbids: running, without the label,
/// made before a moment, and a person's (nobody is exempt). The containers left, and the labels
/// of those removed.
pub(crate) fn remove_outside(
    docker: &Docker,
    (rule, mode): (&str, Mode),
    containers: Vec<Container>,
    made_before: f64,
    homes: &Homes,
) -> (Vec<Container>, Vec<Labels>) {
    let past = |container: &&Container| {
        container.running && container.created < made_before && container.is_outside(&docker.label)
    };
    let found: Vec<Item<&Container>> = containers
        .iter()
        .filter(past)
        .map(|container| Item {
            user: container.owner(homes).to_owned(),
            listed: false,
            what: format!("container {}", container.name),
            thing: container,
        })
        .filter(|item| !item.user.is_empty())
        .collect();
    let end_one = |container: &&Container| {
        stop(&docker.socket, &container.id)?;
        remove(&docker.socket, &container.id)?;
        Ok(true)
    };
    let (removed, _) = forbidden::act(mode, rule, found, end_one, crate::told);
    let gone: BTreeSet<String> = removed.iter().map(|item| item.thing.id.clone()).collect();
    let labels = removed
        .into_iter()
        .map(|item| vec![("user", item.user), ("process", item.thing.name.clone())])
        .collect();
    let mut left = containers;
    left.retain(|container| !gone.contains(&container.id));
    (left, labels)
}

/// Which of the containers outside Slurm a count is of.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct Counted {
    pub(crate) state: &'static str,
    /// Only those made before the moment.
    pub(crate) past: bool,
    pub(crate) user: String,
}

/// How many there are without the label, by state and owner, each in both counts: all, and those
/// past the moment. The counts without an owner are always there, so their alert has a zero to
/// return to.
pub(crate) fn counted(
    containers: &[Container],
    label: &str,
    made_before: f64,
    homes: &Homes,
) -> BTreeMap<Counted, u64> {
    let of = |state, past, user: &str| Counted {
        state,
        past,
        user: user.to_owned(),
    };
    let mut counts = BTreeMap::new();
    for state in ["running", "stopped"] {
        for past in [false, true] {
            counts.insert(of(state, past, ""), 0);
        }
    }
    for container in containers
        .iter()
        .filter(|container| container.is_outside(label))
    {
        let state = if container.running {
            "running"
        } else {
            "stopped"
        };
        let user = container.owner(homes);
        *counts.entry(of(state, false, user)).or_default() += 1;
        if container.created < made_before {
            *counts.entry(of(state, true, user)).or_default() += 1;
        }
    }
    counts
}
