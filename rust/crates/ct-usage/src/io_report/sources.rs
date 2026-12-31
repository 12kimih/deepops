//! The sources of a person's I/O on a mount, and which of them a cancel takes.

use std::collections::BTreeSet;

use ct_notify::slack::text::escape;
use ct_site::Site;
use ct_text::text::natural;
use indexmap::IndexMap;

use super::{MATERIAL, Person, largest, percent};

const LOGINS: &str = "로그인 노드 프로세스";
const OUTSIDE: &str = "Slurm 잡 밖 프로세스";

/// What a source of I/O is.
#[derive(Debug, Clone, PartialEq)]
pub enum What {
    Job(String),
    /// A login process its node ended (its answer, [`Source::ended`]).
    Process {
        pid: i64,
        comm: String,
    },
    /// A node's logins; how much of them is to go, for one a cancel takes.
    Login {
        take: f64,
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
    /// The person and the mount.
    pub of: String,
}

impl Source {
    fn host(&self) -> &str {
        self.hosts.first().map_or("", String::as_str)
    }

    /// Its id among those cancelled.
    pub fn id(&self) -> String {
        match &self.what {
            What::Job(job) => job.clone(),
            What::Process { pid, .. } => format!("{} process {pid} {}", self.host(), self.of),
            What::Login { .. } => format!("{} login {}", self.host(), self.of),
            What::Node => format!("{} node {}", self.host(), self.of),
        }
    }

    /// As a text names it.
    pub fn name(&self) -> String {
        match &self.what {
            What::Job(job) => format!("잡 `{job}`"),
            What::Process { comm, pid } => {
                format!("프로세스 `{}` (PID {pid})", escape(comm))
            }
            What::Node => OUTSIDE.to_owned(),
            What::Login { .. } => LOGINS.to_owned(),
        }
    }

    /// As a bullet: where it runs, what it is and its share.
    pub fn line(&self) -> String {
        let hosts: Vec<String> = self.hosts.iter().map(|host| format!("`{host}`")).collect();
        let (hosts, name, share) = (hosts.join(", "), self.name(), percent(self.share));
        format!("- {hosts} {name}: {share}")
    }

    /// A process of these logins that did such a part of them, as its node says.
    #[must_use]
    pub fn ended(&self, pid: i64, comm: &str, part: f64) -> Self {
        Source {
            what: What::Process {
                pid,
                comm: comm.to_owned(),
            },
            hosts: self.hosts.clone(),
            share: self.share * part,
            proven: self.proven * part,
            of: self.of.clone(),
        }
    }
}

impl Person {
    /// Their sources on the mount, the largest first: every job with its nodes summed, their
    /// logins on each node, and what the server measured from a node they run no job on. Those
    /// `gone` were cancelled already, though the window still holds their I/O.
    pub fn parts(&self, gone: &BTreeSet<String>, site: &Site) -> Vec<Source> {
        let scale = if self.seconds == 0.0 {
            0.0
        } else {
            self.share / self.seconds
        };
        let of = format!("{} {}", self.user, self.mount);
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
                of: of.clone(),
            }
        };
        let mut found: Vec<Source> = jobs.into_iter().map(job).collect();
        let measured = |what: What, host: &str, share: f64| Source {
            what,
            hosts: vec![host.to_owned()],
            share,
            proven: share,
            of: of.clone(),
        };
        let logins = self.logins.iter();
        found.extend(
            logins
                .map(|(host, seconds)| measured(What::Login { take: 1.0 }, host, seconds * scale)),
        );
        let nodes = self.nodes.iter();
        found.extend(nodes.map(|(host, seconds)| measured(What::Node, host, seconds * scale)));
        found.retain(|source| !gone.contains(&source.id()));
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
    /// Jobs the estimate alone would have taken.
    pub unproven: Vec<Source>,
}

impl Targets {
    /// The sources of a person to act on, the largest first, until what is left of their share is
    /// under the rule's, and only those that are a material part of it: the jobs, and the logins
    /// on the nodes of `logins`, whose processes the node itself measures and ends, each with how
    /// much of it is to go. A job counts by its proven part alone.
    pub fn of(
        person: &Person,
        share: f64,
        gone: &BTreeSet<String>,
        logins: &BTreeSet<String>,
        site: &Site,
    ) -> Self {
        let take = picked(person, share, (gone, logins, site), |source| source.proven);
        let mut unproven = picked(person, share, (gone, logins, site), |source| source.share);
        let taken: BTreeSet<String> = take.iter().map(Source::id).collect();
        unproven
            .retain(|source| matches!(source.what, What::Job(_)) && !taken.contains(&source.id()));
        Targets { take, unproven }
    }
}

fn picked(
    person: &Person,
    share: f64,
    (gone, logins, site): (&BTreeSet<String>, &BTreeSet<String>, &Site),
    of: fn(&Source) -> f64,
) -> Vec<Source> {
    // What went already is no part of what is left, though the mean still holds its I/O.
    let all = person.parts(gone, site);
    let mut left = all.iter().fold(0.0, |total, source| total + of(source));
    let mut found = Vec::new();
    for mut source in largest(all, of) {
        let own = of(&source);
        if left < share || own < MATERIAL * share {
            break;
        }
        let ends = logins.contains(source.host());
        let part = match &mut source.what {
            What::Job(_) => 1.0,
            What::Login { take } if ends => {
                // Under the share is under it: the least more than what is over it.
                *take = ((left - share) / own + 0.01).min(1.0);
                *take
            }
            _ => continue,
        };
        left -= own * part;
        found.push(source);
    }
    found
}
