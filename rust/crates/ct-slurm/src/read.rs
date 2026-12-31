//! Slurm's JSON replies, read through its own clients or the host's share.
//!
//! Free text such as a job name is a plain value there, so it can never pose as another field.
//! Every read, and the fields relied on in it, stands in one table: a release that renames a
//! field fails the read with that field's name, never with figures quietly read as zero.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::env;
use std::io::{self, Read as _, Write as _};
use std::os::fd::AsRawFd as _;
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::rc::Rc;
use std::sync::LazyLock;
use std::time::Duration;

use ct_site::Site;
use ct_sys::exits::{Failure, numbered, reason};
use ct_sys::proc::{self, Call};
use ct_sys::{output, signals};
use ct_text::json::{self, Records};
use ct_text::text::{lines, repr, strip};
use ct_text::{Json, number};
use indexmap::IndexSet;
use nix::sys::socket::{AddressFamily, SockFlag, SockType, UnixAddr, connect, socket};

use crate::node_conf;
pub use crate::tables::ASK_SECONDS;
use crate::tables::{QUERIES, SHARE_ENV, SHARE_SOCKET, TIMEOUT, TWIN};

/// A read of Slurm: its command, the key of its list and the fields the tools rely on.
#[derive(Debug, Clone, Copy)]
pub struct Query {
    pub kind: &'static str,
    pub command: &'static [&'static str],
    pub list: &'static str,
    pub fields: &'static [&'static str],
    /// The same whoever asks, so the host's share may answer it.
    pub shared: bool,
    /// Its records name a cluster, and those of the reply's own are meant.
    pub of_one_cluster: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Kind {
    Nodes,
    Partitions,
    Jobs,
    JobsDetail,
    /// Those of every partition and person, begun or to begin.
    Reservations,
    Qos,
    Config,
    Associations,
    Accounting,
    Usage,
    Clusters,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::Nodes => "nodes",
            Kind::Partitions => "partitions",
            Kind::Jobs => "jobs",
            Kind::JobsDetail => "jobs_detail",
            Kind::Reservations => "reservations",
            Kind::Qos => "qos",
            Kind::Config => "config",
            Kind::Associations => "associations",
            Kind::Accounting => "accounting",
            Kind::Usage => "usage",
            Kind::Clusters => "clusters",
        }
    }

    pub fn query(self) -> &'static Query {
        const NOTHING: Query = Query {
            kind: "",
            command: &[],
            list: "",
            fields: &[],
            shared: false,
            of_one_cluster: false,
        };
        QUERIES
            .iter()
            .find(|query| query.kind == self.name())
            .unwrap_or(&NOTHING)
    }

    fn program(self) -> &'static str {
        self.query().command.first().copied().unwrap_or_default()
    }
}

/// A read of Slurm that gave no answer; its text is one line on why.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum Error {
    /// The Slurm client is not installed here, and none will be by waiting.
    #[error("{0} not found; run this on a Slurm client.")]
    Missing(String),
    /// The client ran and failed, or did not answer in time.
    #[error("{0}")]
    Failed(String),
    /// A reply without what the tools rely on.
    #[error("{0}")]
    Schema(String),
    /// A job id that does not lead to exactly one job to act on.
    #[error("{0}")]
    NotOneJob(String),
}

impl From<Error> for Failure {
    fn from(error: Error) -> Self {
        // A client ended by the signal that ends this process is not Slurm's failure.
        if let Err(stopped) = signals::check() {
            return stopped;
        }
        match error {
            Error::Missing(_) => Failure::CannotRun(error.to_string()),
            _ => Failure::NoAnswer(error.to_string()),
        }
    }
}

/// How Slurm is reached: how long a client may take, and the host's share.
///
/// A throttled request does not fail: the client sleeps and retries it for ever, printing
/// nothing. Every call is therefore bounded, and running out of time is reported as what it
/// most likely is.
#[derive(Debug, Clone)]
pub struct Slurm {
    timeout: Duration,
    share: String,
}

/// Fields of a job a tool reads that a reply need not have, kept beside those of the table. One
/// that is in neither is passed over, and a program that asks for it ends with its name: whoever
/// needs another names it here.
const JOB_EXTRAS: &[&str] = &[
    "command",
    "current_working_directory",
    "gres_detail",
    "requeue",
    "batch_flag",
    "restart_cnt",
    "standard_error",
    "standard_output",
];

/// One reply, its records checked for their fields.
#[derive(Debug, Clone, Default)]
pub struct Reply {
    pub data: Json,
    list: &'static str,
}

impl Reply {
    pub fn records(&self) -> &[Json] {
        self.data.get(self.list).items()
    }

    /// The records, taken out of the reply: a large one is let go record by record as they are
    /// read into a program's own types.
    pub fn into_records(self) -> impl Iterator<Item = Json> {
        let records = match self.data {
            Json::Map(mut map) => map.remove(self.list),
            _ => None,
        };
        match records {
            Some(Json::List(records)) => records.into_iter(),
            _ => Vec::new().into_iter(),
        }
    }

    /// The cluster's name in the reply's meta block, or "".
    pub fn cluster(&self) -> &str {
        self.data.dig(&["meta", "slurm", "cluster"]).text()
    }

    /// A reply made of records, for a test or a caller that has them already.
    pub fn of(kind: Kind, records: Vec<Json>) -> Self {
        let list = kind.query().list;
        Reply {
            data: json::object([(list, Json::List(records))]),
            list,
        }
    }
}

impl Slurm {
    /// As this process's environment has it: $`CLUSTER_TOOLS_TIMEOUT`, and the share's socket.
    pub fn from_env() -> Self {
        let share = env::var(SHARE_ENV).unwrap_or_else(|_| SHARE_SOCKET.to_owned());
        Slurm {
            timeout: Duration::from_secs(timeout_setting()),
            share,
        }
    }

    /// Standard output of a Slurm client's command.
    pub fn run<S: AsRef<str>>(&self, command: &[S]) -> Result<String, Error> {
        let program = command.first().map_or("", AsRef::as_ref);
        let failed = |why: String| Error::Failed(format!("{program}: {why}"));
        // An array's task list comes whole: the client cuts it to 64 bytes by default, and every
        // count of the tasks came out short (scontrol(1), SLURM_BITSTR_LEN).
        let call = Call::new(command.iter().map(AsRef::as_ref), self.timeout);
        match call.env("SLURM_BITSTR_LEN", "0").run() {
            Ok(done) if done.status == 0 => Ok(done.stdout),
            Ok(done) => Err(failed(match lines(strip(&done.stderr)).first() {
                Some(line) => (*line).to_owned(),
                None => format!("{program} exited with status {}", done.status),
            })),
            Err(proc::Error::NotFound(_)) => Err(Error::Missing(program.to_owned())),
            Err(proc::Error::Timeout(_)) => Err(failed(format!(
                "no answer in {} s (slurmctld slow, or rate limiting your requests)",
                self.timeout.as_secs()
            ))),
            Err(proc::Error::NotStarted { error, .. }) => Err(failed(reason(&error))),
            Err(error @ proc::Error::Stopped) => Err(failed(error.to_string())),
        }
    }

    /// A read of every record.
    pub fn load(&self, kind: Kind) -> Result<Reply, Error> {
        let shared = if kind.query().shared {
            self.shared(kind)?
        } else {
            None
        };
        let reply = match shared {
            Some(text) => parse(kind, &text, ""),
            None => parse(kind, &self.run(kind.query().command)?, ""),
        };
        Ok(sized(kind, reply?))
    }

    /// A read with more on its command line: names of records, or sacct's selection.
    pub fn load_some<S: AsRef<str>>(&self, kind: Kind, more: &[S]) -> Result<Reply, Error> {
        let command: Vec<&str> = kind
            .query()
            .command
            .iter()
            .copied()
            .chain(more.iter().map(AsRef::as_ref))
            .collect();
        Ok(sized(kind, parse(kind, &self.run(&command)?, "")?))
    }

    /// A read of another cluster of the accounting database: its own controller answers what
    /// scontrol asks, the database the rest for every cluster alike.
    pub fn load_of(&self, kind: Kind, cluster: &str) -> Result<Reply, Error> {
        if cluster.is_empty() {
            return self.load(kind);
        }
        let mut command: Vec<String> = kind
            .query()
            .command
            .iter()
            .map(|&word| word.to_owned())
            .collect();
        if kind.program() == "scontrol" {
            command.insert(1, format!("--clusters={cluster}"));
        }
        parse(kind, &self.run(&command)?, cluster)
    }

    /// The names of the clusters of the accounting database a controller serves now.
    pub fn served(&self) -> Result<Vec<String>, Error> {
        let reply = self.load(Kind::Clusters)?;
        let live = reply
            .records()
            .iter()
            .filter(|cluster| cluster.dig(&["controller", "host"]).truthy());
        let mut names: Vec<String> = live
            .map(|cluster| cluster.get("name").text().to_owned())
            .collect();
        let site = Site::load();
        names.sort_by_cached_key(|name| site.host_key(name));
        Ok(names)
    }

    /// Slurm's reply from the host's share, which reads it once for everyone on the host. None
    /// where the caller reads Slurm itself: no share here, one that cannot be reached, or a
    /// Slurm that shows each person their own.
    fn shared(&self, kind: Kind) -> Result<Option<String>, Error> {
        if self.share.is_empty() || !Path::new(&self.share).exists() {
            return Ok(None);
        }
        let Ok(mut socket) = at_once(Path::new(&self.share)) else {
            return Ok(None);
        };
        // The share reads Slurm within a bound of its own before it answers.
        let patience = self.timeout + Duration::from_secs(5);
        let mut reply = Vec::new();
        let asked = socket
            .set_read_timeout(Some(patience))
            .and_then(|()| socket.set_write_timeout(Some(patience)))
            .and_then(|()| socket.write_all(format!("{}\n", kind.name()).as_bytes()))
            .and_then(|()| socket.read_to_end(&mut reply));
        if let Err(error) = asked {
            let why = if error.kind() == io::ErrorKind::WouldBlock {
                "timed out".to_owned()
            } else {
                numbered(&error)
            };
            return Err(Error::Failed(format!(
                "the host's shared Slurm read ({}): {why}",
                self.share
            )));
        }
        let (head, body) = match reply.iter().position(|&b| b == b'\n') {
            Some(end) => (
                reply.get(..end).unwrap_or_default(),
                reply.get(end + 1..).unwrap_or_default(),
            ),
            None => (reply.as_slice(), [].as_slice()),
        };
        match head {
            b"ok" => Ok(Some(String::from_utf8_lossy(body).into_owned())),
            b"private" => Ok(None),
            _ => {
                let head = String::from_utf8_lossy(head);
                let why = head.split_once(' ').map_or("", |(_, why)| why);
                Err(Error::Failed(if why.is_empty() {
                    format!("{}: no answer", self.share)
                } else {
                    why.to_owned()
                }))
            }
        }
    }
}

/// A connection to a unix socket, never waited for: a share that takes no more callers, its queue
/// full, would else hold each new one for ever, since no timeout of a socket bounds the way in.
fn at_once(path: &Path) -> io::Result<UnixStream> {
    let flags = SockFlag::SOCK_CLOEXEC | SockFlag::SOCK_NONBLOCK;
    let socket = socket(AddressFamily::Unix, SockType::Stream, flags, None)?;
    connect(socket.as_raw_fd(), &UnixAddr::new(path)?)?;
    let stream = UnixStream::from(socket);
    stream.set_nonblocking(false)?;
    Ok(stream)
}

/// The bound of a client's call: a value that is no positive number of seconds is named and
/// ignored, so a typing error never stops every command.
fn timeout_setting() -> u64 {
    static SETTING: LazyLock<u64> = LazyLock::new(|| {
        let raw = env::var("CLUSTER_TOOLS_TIMEOUT").unwrap_or_default();
        if raw.is_empty() {
            return TIMEOUT;
        }
        let seconds = number::parse_int(&raw)
            .and_then(|n| u64::try_from(n).ok())
            .filter(|&n| n > 0);
        seconds.unwrap_or_else(|| {
            let raw = repr(&raw);
            output::say(&format!(
                "$CLUSTER_TOOLS_TIMEOUT={raw} is not a positive number of seconds; using {TIMEOUT}"
            ));
            TIMEOUT
        })
    });
    *SETTING
}

/// Slurm as one answer made of several parts asks it: each kind is read the first time a part asks
/// for it, and its failure is as final as its reply, so a database that does not answer is waited
/// for once.
pub struct Once<'s> {
    slurm: &'s Slurm,
    known: RefCell<HashMap<Kind, Result<Rc<Reply>, Error>>>,
}

impl<'s> Once<'s> {
    pub fn of(slurm: &'s Slurm) -> Self {
        Once {
            slurm,
            known: RefCell::default(),
        }
    }

    pub fn load(&self, kind: Kind) -> Result<Rc<Reply>, Error> {
        if let Some(known) = self.known.borrow().get(&kind) {
            return known.clone();
        }
        let read = self.slurm.load(kind).map(Rc::new);
        self.known.borrow_mut().insert(kind, read.clone());
        read
    }
}

/// The names partitions had before, each with the one it has now: the site's own
/// (`slurm_partitions_renamed`, the facts' `partitions_renamed`).
#[derive(Debug, Clone, Default)]
pub struct Renamed(HashMap<String, String>);

impl Renamed {
    pub fn of(said: &Json) -> Self {
        let Json::Map(said) = said else {
            return Renamed::default();
        };
        let names = said.iter();
        Renamed(
            names
                .map(|(old, new)| (old.to_owned(), new.text().to_owned()))
                .collect(),
        )
    }

    fn load() -> Self {
        Renamed::of(Site::load().get("partitions_renamed"))
    }

    fn now<'n>(&'n self, name: &'n str) -> &'n str {
        self.0.get(name).map_or(name, String::as_str)
    }
}

/// The partition people know of a partition or of its twin, by the name it has now; of several,
/// each once.
///
/// A GPU partition CPU-only jobs may use too has twins over the same nodes for those jobs alone,
/// one for its nodes whose GPUs' jobs leave the same CPUs, which is its `MaxCPUsPerNode`. Slurm
/// needs them all; people know one.
pub fn own_partition(names: &str, renamed: &Renamed) -> String {
    let own = names
        .split(',')
        .map(|name| renamed.now(twin_of(name).unwrap_or(name)));
    own.collect::<IndexSet<_>>()
        .into_iter()
        .collect::<Vec<_>>()
        .join(",")
}

/// The partition this is a twin of by its name: [`TWIN`] after it, and a number from the second on,
/// in ASCII digits as the role writes it.
fn twin_of(name: &str) -> Option<&str> {
    let (own, number) = name.rsplit_once(TWIN)?;
    let numbered = number.bytes().all(|digit| digit.is_ascii_digit());
    numbered.then_some(own)
}

/// What a twin lets jobs without GPUs hold, as its partition's `cpu_jobs` keep it.
fn cpu_jobs_of(twin: &Json) -> Json {
    let total = twin.dig(&["nodes", "total"]);
    let total = if total.truthy() {
        total.clone()
    } else {
        0.into()
    };
    json::object([
        ("partition", twin.get("name").clone()),
        ("nodes", twin.dig(&["nodes", "configured"]).text().into()),
        ("total", total),
        (
            "per_node",
            num(twin.dig(&["maximums", "cpus_per_node"])).into(),
        ),
    ])
}

/// Puts each twin's records under its partition's name: a job's partitions and a node's. Of the
/// partitions the twins themselves are left out, each kept in its partition's maximums as one of
/// `cpu_jobs`. So with a partition the site renamed or merged into another, which Slurm keeps,
/// closed, until its last job ends and its accounting for good: its records are the other's.
fn one_pool(kind: Kind, records: &mut Vec<Json>, renamed: &Renamed) {
    match kind {
        Kind::Partitions => {
            let named = |name: &str| {
                let mut places = records.iter();
                places.rposition(|partition| partition.get("name").text() == name)
            };
            let twins: Vec<(usize, usize)> = records
                .iter()
                .enumerate()
                .filter_map(|(place, twin)| {
                    Some((place, named(twin_of(twin.get("name").text())?)?))
                })
                .collect();
            for &(place, own) in &twins {
                let limit = records.get(place).map(cpu_jobs_of);
                let maximums = records.get_mut(own).and_then(|own| match own {
                    Json::Map(own) => own.get_mut("maximums"),
                    _ => None,
                });
                if let (Some(limit), Some(maximums)) = (limit, maximums) {
                    if !matches!(maximums, Json::Map(_)) {
                        *maximums = json::object([]);
                    }
                    let mut limits = maximums.get("cpu_jobs").items().to_vec();
                    limits.push(limit);
                    put(maximums, "cpu_jobs", Json::List(limits));
                }
            }
            let names: HashSet<String> = records
                .iter()
                .map(|partition| partition.get("name").text().to_owned())
                .collect();
            let mut place = 0..;
            records.retain(|partition| {
                let (place, name) = (place.next(), partition.get("name").text());
                let now = renamed.now(name);
                let gone = now != name && names.contains(now);
                !gone && !twins.iter().any(|&(twin, _)| Some(twin) == place)
            });
        }
        Kind::Nodes => {
            for node in records {
                let partitions = node.get("partitions").items().iter();
                let own: IndexSet<String> = partitions
                    .map(|partition| own_partition(partition.text(), renamed))
                    .collect();
                let own = own.into_iter().map(Json::from).collect();
                put(node, "partitions", Json::List(own));
            }
        }
        Kind::Jobs | Kind::JobsDetail | Kind::Accounting | Kind::Usage => {
            for job in records {
                let own = own_partition(job.get("partition").text(), renamed);
                put(job, "partition", own.into());
            }
        }
        Kind::Reservations | Kind::Qos | Kind::Config | Kind::Associations | Kind::Clusters => {}
    }
}

/// A reply of this cluster's nodes with the sizes only its slurm.conf shows, any other as it is.
fn sized(kind: Kind, mut reply: Reply) -> Reply {
    if kind == Kind::Nodes
        && let Json::Map(map) = &mut reply.data
        && let Some(Json::List(nodes)) = map.get_mut(reply.list)
    {
        node_conf::own_sizes(nodes, &node_conf::text());
    }
    reply
}

fn put(record: &mut Json, key: &str, value: Json) {
    if let Json::Map(record) = record {
        record.insert(key, value);
    }
}

/// Slurm's text, parsed, made printable and checked, each partition's twin under its name; of one
/// cluster's records where the read means one: `cluster`, or the one the reply comes from.
pub fn parse(kind: Kind, text: &str, cluster: &str) -> Result<Reply, Error> {
    let query = kind.query();
    let schema = |what: String| Error::Schema(format!("{}: {what}", kind.program()));
    let parsed = match kind {
        // By far the largest reply: thousands of records of a hundred fields each.
        Kind::Jobs | Kind::JobsDetail => {
            let fields: Vec<&str> = query.fields.iter().chain(JOB_EXTRAS).copied().collect();
            let list = query.list;
            json::parse_records(
                text,
                Records {
                    list,
                    fields: &fields,
                },
            )
        }
        _ => json::parse(text),
    };
    let data =
        parsed.map_err(|error| schema(format!("unreadable JSON for {}: {error}", kind.name())))?;
    if !matches!(data, Json::Map(_)) {
        return Err(schema(format!(
            "the reply for {} is not a JSON object",
            kind.name()
        )));
    }
    let mut reply = Reply {
        data: data.printable(),
        list: query.list,
    };
    check(kind, &reply.data)?;
    if query.of_one_cluster {
        let here = if cluster.is_empty() {
            reply.cluster().to_owned()
        } else {
            cluster.to_owned()
        };
        if let Json::Map(map) = &mut reply.data
            && let Some(Json::List(records)) = map.get_mut(query.list)
        {
            records.retain(|record| record.get("cluster").text() == here);
        }
    }
    if let Json::Map(map) = &mut reply.data
        && let Some(Json::List(records)) = map.get_mut(query.list)
    {
        one_pool(kind, records, &Renamed::load());
    }
    Ok(reply)
}

/// What is missing of a reply. An error Slurm reported inside it is one too: it would else
/// leave an empty list that reads as an idle cluster.
fn check(kind: Kind, data: &Json) -> Result<(), Error> {
    let query = kind.query();
    let release = match data.dig(&["meta", "slurm"]).find("release") {
        Some(Json::Str(release)) => release.as_str(),
        _ => "?",
    };
    if let Some(error) = data.get("errors").items().first() {
        let words = [error.get("description"), error.get("error")]
            .into_iter()
            .find(|said| said.truthy());
        let words = words.unwrap_or(error.get("error"));
        let words = words.as_str().map_or_else(|| words.repr(), str::to_owned);
        return Err(Error::Schema(format!(
            "Slurm {release} reported an error reading {}: {words}",
            kind.name()
        )));
    }
    let object = |record: &Json| matches!(record, Json::Map(_));
    let found = data.get(query.list);
    let records = match found {
        Json::Map(_) if kind == Kind::Config => std::slice::from_ref(found),
        Json::List(records) if kind != Kind::Config && records.iter().all(object) => records,
        _ => {
            let shape = if kind == Kind::Config {
                "object"
            } else {
                "list"
            };
            return Err(Error::Schema(format!(
                "Slurm {release} gave no '{}' {shape} for {}; cluster_tools.slurm.QUERIES needs updating for this release",
                query.list,
                kind.name()
            )));
        }
    };
    for record in records {
        let missing: Vec<&str> = query
            .fields
            .iter()
            .copied()
            .filter(|field| record.find(field).is_none())
            .collect();
        if !missing.is_empty() {
            return Err(Error::Schema(format!(
                "Slurm {release} {} lack {}; cluster_tools.slurm.FIELDS needs updating for this release",
                kind.name(),
                missing.join(", ")
            )));
        }
    }
    Ok(())
}

/// A Slurm JSON number: a {"set", "infinite", "number"} object or a plain one. None for one
/// unset, infinite or absent.
pub fn num(value: &Json) -> Option<i64> {
    match value {
        Json::Map(_) if value.get("set").truthy() && !value.get("infinite").truthy() => {
            value.get("number").as_int()
        }
        Json::Int(n) => Some(*n),
        _ => None,
    }
}

/// A Slurm JSON CPU time in seconds. The microseconds may exceed a second (sacct sums them
/// per step), so they are added, not appended.
pub fn seconds(value: &Json) -> f64 {
    let part = |key| value.get(key).as_float().unwrap_or(0.0);
    part("seconds") + part("microseconds") / 1e6
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::sync::mpsc;
    use std::thread;

    use nix::sys::socket::{Backlog, bind, listen};

    use super::*;

    #[test]
    fn a_twin_stands_under_its_partitions_name() {
        let own = |names| own_partition(names, &Renamed::default());
        assert_eq!(own("a,a.cpu,b.cpu2,a.cpu12,a.cpux"), "a,b,a.cpux");
        assert_eq!(own(""), "");
        let renamed = Renamed::of(&json::object([("b", "a".into())]));
        assert_eq!(own_partition("b,a.cpu,b.cpu,c", &renamed), "a,c");
    }

    #[test]
    fn a_share_whose_queue_is_full_is_passed_over() {
        let place = env::temp_dir().join(format!("ct-slurm-share-{}", std::process::id()));
        drop(fs::remove_file(&place));
        let server = socket(
            AddressFamily::Unix,
            SockType::Stream,
            SockFlag::SOCK_CLOEXEC,
            None,
        )
        .unwrap();
        bind(server.as_raw_fd(), &UnixAddr::new(&place).unwrap()).unwrap();
        listen(&server, Backlog::new(0).unwrap()).unwrap();
        let mut waiting = Vec::new();
        while let Ok(caller) = at_once(&place) {
            waiting.push(caller);
        }
        let slurm = Slurm {
            timeout: Duration::from_secs(1),
            share: place.to_string_lossy().into_owned(),
        };
        let (told, answer) = mpsc::channel();
        thread::spawn(move || told.send(slurm.shared(Kind::Nodes)));
        let answer = answer.recv_timeout(Duration::from_secs(10));
        fs::remove_file(&place).unwrap();
        assert_eq!(answer, Ok(Ok(None)), "{} callers wait", waiting.len());
    }

    #[test]
    fn every_kind_has_its_read() {
        // A match, so that a new kind is named here too.
        let after = |kind| match kind {
            Kind::Nodes => Some(Kind::Partitions),
            Kind::Partitions => Some(Kind::Jobs),
            Kind::Jobs => Some(Kind::JobsDetail),
            Kind::JobsDetail => Some(Kind::Reservations),
            Kind::Reservations => Some(Kind::Qos),
            Kind::Qos => Some(Kind::Config),
            Kind::Config => Some(Kind::Associations),
            Kind::Associations => Some(Kind::Accounting),
            Kind::Accounting => Some(Kind::Usage),
            Kind::Usage => Some(Kind::Clusters),
            Kind::Clusters => None,
        };
        let kinds: Vec<Kind> =
            std::iter::successors(Some(Kind::Nodes), |&kind| after(kind)).collect();
        for kind in &kinds {
            assert_eq!(kind.query().kind, kind.name());
            assert!(!kind.program().is_empty() && !kind.query().list.is_empty());
        }
        assert_eq!(kinds.len(), QUERIES.len());
    }
}
