//! The sources of a person's I/O on a mount, and which of them a cancel takes.

use std::collections::BTreeSet;

use ct_notify::slack::text::escape;
use ct_site::Site;
use ct_text::text::natural;
use indexmap::IndexMap;

use super::{MATERIAL, Person, largest, percent};

const LOGINS: &str = "로그인 노드 프로세스";
const REST: &str = "그 외 로그인 노드 프로세스";
const OUTSIDE: &str = "Slurm 잡 밖 프로세스";

/// What a source of I/O is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum What {
    Job(String),
    Process {
        key: String,
        pid: i64,
        comm: String,
        measured: bool,
    },
    /// What is left of a node's logins; `named` beside processes that are.
    Login {
        named: bool,
    },
    /// What the server measured from a node the person runs no job on.
    Node,
}

/// A source of a person's I/O on a mount.
#[derive(Debug, Clone, PartialEq)]
pub struct Source {
    pub what: What,
    pub hosts: Vec<String>,
    pub share: f64,
    /// The part of the share that is proven: of a login all of it, measured on the server.
    pub proven: f64,
}

impl Source {
    fn host(&self) -> &str {
        self.hosts.first().map_or("", String::as_str)
    }

    /// Its id among those cancelled.
    pub fn id(&self) -> String {
        match &self.what {
            What::Job(job) => job.clone(),
            What::Process { key, .. } => format!("{} {key}", self.host()),
            What::Login { .. } => format!("{} login", self.host()),
            What::Node => format!("{} node", self.host()),
        }
    }

    /// As a text names it.
    pub fn name(&self) -> String {
        match &self.what {
            What::Job(job) => format!("잡 `{job}`"),
            What::Process { comm, pid, .. } => {
                format!("프로세스 `{}` (PID {pid})", escape(comm))
            }
            What::Node => OUTSIDE.to_owned(),
            What::Login { named } => if *named { REST } else { LOGINS }.to_owned(),
        }
    }

    /// As a bullet: where it runs, what it is and its share.
    pub fn line(&self) -> String {
        let hosts: Vec<String> = self.hosts.iter().map(|host| format!("`{host}`")).collect();
        let (hosts, name, share) = (hosts.join(", "), self.name(), percent(self.share));
        format!("- {hosts} {name}: {share}")
    }

    /// Whether a cancel can end it.
    fn can_end(&self) -> bool {
        matches!(self.what, What::Job(_) | What::Process { .. })
    }
}

impl Person {
    /// Their sources on the mount, the largest first: every job with its nodes summed, every
    /// process that is named, what is left of each node's logins, and what the server measured
    /// from a node they run no job on. Those `gone` were cancelled already, though the window
    /// still holds their I/O.
    pub fn parts(&self, gone: &BTreeSet<String>, site: &Site) -> Vec<Source> {
        let scale = if self.seconds == 0.0 {
            0.0
        } else {
            self.share / self.seconds
        };
        let mut jobs: IndexMap<&str, (f64, f64, BTreeSet<&str>)> = IndexMap::new();
        for time in &self.jobs {
            let (seconds, _, hosts) = jobs.entry(&time.job).or_default();
            *seconds += time.seconds;
            hosts.insert(&time.host);
        }
        for time in &self.proven {
            if let Some((_, proven, _)) = jobs.get_mut(time.job.as_str()) {
                *proven += time.seconds;
            }
        }
        let job = |(job, (seconds, proven, hosts)): (&str, (f64, f64, BTreeSet<&str>))| {
            let mut hosts: Vec<String> = hosts.into_iter().map(str::to_owned).collect();
            hosts.sort_by_cached_key(|host| site.host_key(host));
            Source {
                what: What::Job(job.to_owned()),
                hosts,
                share: seconds * scale,
                proven: proven.min(seconds) * scale,
            }
        };
        let mut found: Vec<Source> = jobs.into_iter().map(job).collect();
        let measured = |what: What, host: &str, share: f64| Source {
            what,
            hosts: vec![host.to_owned()],
            share,
            proven: share,
        };
        for (host, seconds) in &self.logins {
            let named = self
                .processes
                .iter()
                .filter(|process| process.host == *host);
            let mut left = 0.0;
            let mut any = false;
            for process in named {
                let what = What::Process {
                    key: process.key.clone(),
                    pid: process.pid,
                    comm: process.comm.clone(),
                    measured: process.measured,
                };
                found.push(measured(what, host, seconds * scale * process.part));
                left += process.part;
                any = true;
            }
            let rest = seconds * scale * (1.0 - left).max(0.0);
            if rest > 0.0 {
                found.push(measured(What::Login { named: any }, host, rest));
            }
        }
        let nodes = self.nodes.iter();
        found.extend(nodes.map(|(host, seconds)| measured(What::Node, host, seconds * scale)));
        found.retain(|source| !source.can_end() || !gone.contains(&source.id()));
        found.sort_by(|one, other| {
            let place = |source: &Source| match &source.what {
                What::Job(job) => (false, natural(job), None),
                _ => (true, Vec::new(), Some(site.host_key(source.host()))),
            };
            let by_share = other.share.total_cmp(&one.share);
            by_share.then_with(|| place(one).cmp(&place(other)))
        });
        found
    }
}

/// What a cancel takes.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Targets {
    pub take: Vec<Source>,
    /// Named processes passed over, whose part is not measured: a cancel never rests on a figure
    /// nobody read.
    pub unmeasured: Vec<Source>,
    /// Jobs the estimate alone would have taken.
    pub unproven: Vec<Source>,
}

impl Targets {
    /// The sources of a person to cancel, the largest first, until what is left of their share
    /// is under the rule's, and only those that are a material part of it. The rest of a node's
    /// logins is no one process and is passed over, but on the nodes of `unnamed`, for a reader
    /// that cannot name processes. A job counts by its proven part alone.
    pub fn of(
        person: &Person,
        share: f64,
        gone: &BTreeSet<String>,
        unnamed: &BTreeSet<String>,
        site: &Site,
    ) -> Self {
        let mut found = Targets::default();
        let proven = |source: &Source| source.proven;
        found.take = picked(
            person,
            share,
            (gone, unnamed, site),
            proven,
            &mut found.unmeasured,
        );
        let estimated = |source: &Source| source.share;
        let estimate = picked(
            person,
            share,
            (gone, unnamed, site),
            estimated,
            &mut Vec::new(),
        );
        let taken: BTreeSet<String> = found.take.iter().map(Source::id).collect();
        let only =
            |source: &Source| matches!(source.what, What::Job(_)) && !taken.contains(&source.id());
        found.unproven = estimate.into_iter().filter(only).collect();
        found
    }
}

fn picked(
    person: &Person,
    share: f64,
    (gone, unnamed, site): (&BTreeSet<String>, &BTreeSet<String>, &Site),
    of: fn(&Source) -> f64,
    unmeasured: &mut Vec<Source>,
) -> Vec<Source> {
    let sum = |total: f64, source: &Source| total + of(source);
    let all = person.parts(&BTreeSet::new(), site);
    // What went already is no part of what is left, though the mean still holds its I/O.
    let went = all
        .iter()
        .filter(|source| !matches!(source.what, What::Login { .. }) && gone.contains(&source.id()));
    let mut left = all.iter().fold(0.0, sum) - went.fold(0.0, sum);
    let mut found = Vec::new();
    for source in largest(person.parts(gone, site), of) {
        let own = of(&source);
        if left < share || own < MATERIAL * share {
            break;
        }
        let take = match &source.what {
            What::Process { measured, .. } if !measured => {
                unmeasured.push(source);
                continue;
            }
            What::Job(_) | What::Process { .. } => true,
            What::Login { .. } => unnamed.contains(source.host()),
            What::Node => false,
        };
        if take {
            found.push(source);
            left -= own;
        }
    }
    found
}
