//! The tunnel programs people run: by name, by script or subcommand, an ssh that forwards a port
//! back, and a tailscaled that shares more than itself.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ct_sys::{output, procfs};
use ct_text::Json;
use ct_text::json::{self, Map};
use ct_text::text::partition;
use nix::unistd::getuid;
use regex::Regex;

use super::policy::User;
use super::{Config, NAME, ended_labels};
use crate::fixed;
use crate::forbidden::{self, Item, Judged, Labels, Refusal, Stat};
use crate::host::{self, base};
use crate::unix_http::{self, Reply, Request};

pub(super) const RULE: &str = "tunnel";
/// Programs whose script names the tool (node lt, python3 pagekite.py).
const INTERPRETERS: [&str; 10] = [
    "node", "nodejs", "python", "python3", "ruby", "perl", "bash", "sh", "deno", "bun",
];
const SSH_REVERSE: &str = "ssh -R";
/// ssh(1)'s options, one that takes a word with a colon after it.
const SSH_OPTIONS: &str = "1246ab:c:e:fgi:kl:m:no:p:qstvxAB:CD:E:F:GI:J:KL:MNO:P:Q:R:S:TVw:W:XYy";
static FORWARDS: LazyLock<Regex> = LazyLock::new(|| fixed(r"(?i)^\s*(remoteforward|tunnel)\b"));

/// What a tailscaled may share past itself, each a tunnel program of its own that allowing
/// tailscaled never allows.
///
/// A Funnel serves a port of this host to the whole internet through Tailscale's relays, past
/// the policy as any tunnel; the serve configuration (ipn.ServeConfig) lets one through, at the
/// top or in a foreground session's own. Advertised routes (ipn.Prefs) offer the tailnet's
/// devices outside the networks this host reaches, or every address (an exit node).
#[derive(Debug, Clone, Copy)]
enum Share {
    Funnel,
    Routes,
}

impl Share {
    const ALL: [Share; 2] = [Share::Funnel, Share::Routes];

    fn program(self) -> &'static str {
        match self {
            Share::Funnel => "tailscale funnel",
            Share::Routes => "tailscale routes",
        }
    }

    /// Where tailscaled's `LocalAPI` says so.
    fn url(self) -> &'static str {
        match self {
            Share::Funnel => "/localapi/v0/serve-config",
            Share::Routes => "/localapi/v0/prefs",
        }
    }

    fn is_in(self, answer: &Json) -> bool {
        match self {
            Share::Funnel => {
                let sessions = answer.get("Foreground").as_map().map(Map::iter);
                let sessions = sessions.into_iter().flatten().map(|(_, session)| session);
                let open = |config: &Json| {
                    let ports = config.get("AllowFunnel").as_map();
                    ports.is_some_and(|ports| ports.iter().any(|(_, open)| open.truthy()))
                };
                std::iter::once(answer).chain(sessions).any(open)
            }
            Share::Routes => answer.get("AdvertiseRoutes").truthy(),
        }
    }
}

/// tailscaled's default socket on Linux; the Host its clients send, the only one it answers
/// without a password; and how long it may take.
const SOCKET: &str = "/var/run/tailscale/tailscaled.sock";
const LOCALAPI_HOST: &str = "local-tailscaled.sock";
const LOCALAPI_TIMEOUT: Duration = Duration::from_secs(5);

/// Of each person's programs, the time of a run's asks and the children that may still wait in
/// the kernel: past either no more are asked, and each counts as silent. A person who runs many
/// on a filesystem that never answers costs a run so much and no more, and others' programs
/// nothing.
const ASK_TIME: Duration = Duration::from_secs(10);
const MOST_WAITING: usize = 4;

/// What this run's asks of each user's programs took so far.
#[derive(Debug, Clone, Default)]
pub(super) struct Spent(Arc<Mutex<BTreeMap<i64, Duration>>>);

impl Spent {
    // Taken from a lock whose holder panicked too: a sum of times is whole after each step.
    fn is_over(&self, uid: i64) -> bool {
        let spent = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        spent.get(&uid).is_some_and(|time| *time >= ASK_TIME)
    }

    fn add(&self, uid: i64, time: Duration) {
        let mut spent = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        let own = spent.entry(uid).or_default();
        *own = own.saturating_add(time);
    }
}

/// The tailscaleds ("uid:pid:start") that a child of ours still waits for in the kernel, of this
/// run or an earlier one: their sockets are on a filesystem that does not answer. By /proc alone:
/// a child is of this account and ends its words with whose it is.
pub(super) fn waiting(proc_root: &Path) -> Vec<String> {
    let of = |pid| {
        let words = host::of(proc_root, pid, "cmdline")?;
        let mut words = words.trim_end_matches('\0').rsplit('\0');
        let whose = words.next()?.to_owned();
        words.next().filter(|word| *word == unix_http::FOR)?;
        let uid = procfs::uid(&host::of(proc_root, pid, "status")?)?;
        (uid == i64::from(getuid().as_raw())).then_some(whose)
    };
    host::pids(proc_root).into_iter().filter_map(of).collect()
}

/// A user's process.
#[derive(Debug, Clone)]
pub(super) struct Person {
    pid: u32,
    pub(super) uid: i64,
    /// Every name it goes by: its own, its program's file, what it was started as, its script.
    names: BTreeSet<String>,
    argv: Vec<String>,
}

/// A tunnel program a process is, and whether the site lets people run it.
#[derive(Debug, Clone)]
pub(super) struct Hit {
    pub(super) program: String,
    pub(super) allowed: bool,
}

/// The process of a user the policy is for; None for one gone, or another's.
fn process(config: &Config, proc_root: &Path, pid: u32) -> Option<Person> {
    let uid = procfs::uid(&host::of(proc_root, pid, "status")?)?;
    if !config.is_user(uid) {
        return None;
    }
    let line = host::of(proc_root, pid, "cmdline").unwrap_or_default();
    let argv: Vec<String> = line
        .split('\0')
        .filter(|word| !word.is_empty())
        .map(str::to_owned)
        .collect();
    let mut names = BTreeSet::from([procfs::comm(proc_root, pid)]);
    if let Some(exe) = procfs::link(&proc_root.join(pid.to_string()).join("exe")) {
        let name = base(&exe);
        names.insert(name.strip_suffix(" (deleted)").unwrap_or(name).to_owned());
    }
    if let Some(first) = argv.first().map(|word| base(word)) {
        names.insert(first.to_owned());
        if INTERPRETERS.contains(&first) {
            names.extend(argv.get(1).map(|script| base(script).to_owned()));
        }
    }
    Some(Person {
        pid,
        uid,
        names,
        argv,
    })
}

/// The processes of the users the policy is for, by number.
pub(super) fn processes(config: &Config, proc_root: &Path) -> BTreeMap<u32, Person> {
    host::pids(proc_root)
        .into_iter()
        .filter_map(|pid| Some((pid, process(config, proc_root, pid)?)))
        .collect()
}

/// An option of ssh's and its word, "" for one that takes none.
type SshOption = (char, String);

/// ssh's options, each with its word, and the words after them, as getopt(3) takes them; None
/// for an option ssh does not have.
fn ssh_options(words: &[String]) -> Option<(Vec<SshOption>, &[String])> {
    let mut options = Vec::new();
    let mut left = words;
    while let Some((word, rest)) = left.split_first() {
        let Some(cluster) = word.strip_prefix('-').filter(|cluster| !cluster.is_empty()) else {
            break;
        };
        left = rest;
        if cluster == "-" {
            break;
        }
        let mut cluster = cluster.chars();
        while let Some(option) = cluster.next() {
            let at = SSH_OPTIONS.find(option).filter(|_| option != ':')?;
            let takes = SSH_OPTIONS
                .get(at + 1..)
                .is_some_and(|rest| rest.starts_with(':'));
            if !takes {
                options.push((option, String::new()));
                continue;
            }
            let mut value: String = cluster.by_ref().collect();
            if value.is_empty() {
                let (next, rest) = left.split_first()?;
                value.clone_from(next);
                left = rest;
            }
            options.push((option, value));
        }
    }
    Some((options, left))
}

/// Whether an ssh publishes a port of this host (or a network device) on the one it logs in to:
/// -R, -w, or -o RemoteForward/Tunnel. One to a host of the cluster stays inside. A forward
/// named in the user's own `ssh_config`, or asked for on the running connection, does not show.
fn is_ssh_reverse(argv: &[String], hosts: &[String]) -> bool {
    let Some((options, rest)) = ssh_options(argv.get(1..).unwrap_or_default()) else {
        return false;
    };
    let Some(target) = rest.first() else {
        return false;
    };
    let target = target.strip_prefix("ssh://").unwrap_or(target);
    let target = target.rsplit('@').next().unwrap_or(target);
    let (host, _) = partition(target, ":");
    let reverse = |(option, value): &SshOption| match option {
        'R' | 'w' => true,
        'o' => FORWARDS.is_match(value),
        _ => false,
    };
    !hosts.iter().any(|own| own == host) && options.iter().any(reverse)
}

/// Whether a name is a program's, or a release's file of it (`frpc_linux_amd64_v0.3`).
fn is_program(program: &str, name: &str) -> bool {
    let Some(rest) = name.strip_prefix(program) else {
        return false;
    };
    let release = rest.strip_prefix(['-', '_', '.']).is_some_and(|rest| {
        let version = rest.strip_prefix('v').unwrap_or(rest);
        rest.starts_with("linux") || version.starts_with(|c: char| c.is_ascii_digit())
    });
    rest.is_empty() || release
}

/// The socket a tailscaled listens on: its socket flag (Go's flag package: one dash or two, the
/// value after = or as the next argument), else the default.
fn socket_of(argv: &[String]) -> &str {
    let words = argv.get(1..).unwrap_or_default();
    for (place, word) in words.iter().enumerate() {
        let flag = word.trim_start_matches('-');
        if flag.len() == word.len() {
            continue;
        }
        match flag.split_once('=') {
            Some(("socket", value)) => return value,
            None if flag == "socket" => {
                return words.get(place + 1).map_or(SOCKET, String::as_str);
            }
            _ => {}
        }
    }
    SOCKET
}

impl Person {
    /// Whether this tailscaled shares, asked at its socket as the process sees it (its own
    /// mounts: a job's private /tmp). One whose configuration cannot be read is held to: a
    /// person can hide a socket, not make a share safe.
    fn shares(&self, share: Share, spent: &Spent, proc_root: &Path) -> bool {
        let own = proc_root.join(self.pid.to_string());
        let mut socket = socket_of(&self.argv).to_owned();
        if !socket.starts_with('/') {
            let Some(directory) = procfs::link(&own.join("cwd")) else {
                return true;
            };
            socket = format!("{}/{socket}", directory.trim_end_matches('/'));
        }
        let request = Request {
            method: "GET",
            url: share.url(),
            host: LOCALAPI_HOST,
            timeout: LOCALAPI_TIMEOUT,
        };
        let path = format!("{}/root{socket}", own.display());
        let Some(reply) = self.asked(Path::new(&path), request, spent, proc_root) else {
            return true;
        };
        let text = String::from_utf8(reply.body).unwrap_or_default();
        json::parse(&text).map_or(true, |answer| reply.status != 200 || share.is_in(&answer))
    }
}

impl Person {
    /// What this tailscaled answers. One that a child still waits for is not asked again.
    fn asked(
        &self,
        path: &Path,
        request: Request<'_>,
        spent: &Spent,
        proc_root: &Path,
    ) -> Option<Reply> {
        let stat = host::of(proc_root, self.pid, "stat")?;
        let theirs = format!("{}:", self.uid);
        let whose = format!("{theirs}{}:{}", self.pid, Stat::new(&stat)?.start());
        let left = waiting(proc_root);
        let many = left.iter().filter(|one| one.starts_with(&theirs)).count() >= MOST_WAITING;
        if left.contains(&whose) || many || spent.is_over(self.uid) {
            return None;
        }
        let began = Instant::now();
        let reply = unix_http::ask(path, request, &whose);
        spent.add(self.uid, began.elapsed());
        reply.ok()
    }
}

/// The tunnel programs a process is, and whether the site lets people run each.
pub(super) fn hits(person: &Person, config: &Config, proc_root: &Path) -> Vec<Hit> {
    let mut found: Vec<&str> = Vec::new();
    if person.names.contains("ssh") && is_ssh_reverse(&person.argv, &config.hosts) {
        found.push(SSH_REVERSE);
    }
    if person.names.contains("tailscaled") {
        for share in Share::ALL {
            let watched = config.programs.iter().any(|own| own == share.program());
            if watched && person.shares(share, &config.spent, proc_root) {
                found.push(share.program());
            }
        }
    }
    for program in &config.programs {
        let (name, subcommand) = partition(program, " ");
        let is = if subcommand.is_empty() {
            person.names.iter().any(|own| is_program(name, own))
        } else {
            let mut words = person.argv.iter();
            words.next().is_some_and(|first| base(first) == name)
                && words.next().is_some_and(|second| second == subcommand)
        };
        if is {
            found.push(program);
        }
    }
    found
        .into_iter()
        .map(|program| Hit {
            program: program.to_owned(),
            allowed: config.allowed.iter().any(|own| own == program),
        })
        .collect()
}

/// Ends every tunnel program a person runs that the site does not allow, on the config's mode;
/// the labels of those it ended.
pub(super) fn end(config: &Config, proc_root: &Path) -> Vec<Labels> {
    let barred = |pid| {
        let person = process(config, proc_root, pid)?;
        let hit = hits(&person, config, proc_root)
            .into_iter()
            .find(|hit| !hit.allowed)?;
        Some((person.uid, hit.program))
    };
    // By its owner first, the least that tells a process nobody judges from a user's.
    let is_users = |pid: &u32| {
        let status = host::of(proc_root, *pid, "status").unwrap_or_default();
        procfs::uid(&status).is_some_and(|uid| config.is_user(uid))
    };
    let mut found = Vec::new();
    for pid in host::pids(proc_root).into_iter().filter(is_users) {
        let stat = host::of(proc_root, pid, "stat").unwrap_or_default();
        let Some(stat) = Stat::new(&stat) else {
            continue;
        };
        if let Some((uid, program)) = barred(pid) {
            found.push(Item {
                user: User::Number(uid).name(),
                listed: false,
                what: format!("tunnel program {program} (pid {pid})"),
                thing: (pid, stat.start().to_owned(), program),
            });
        }
    }
    let end_one = |(pid, start, _): &(u32, String, String)| {
        let judge = || match barred(*pid) {
            Some(_) => Ok(()),
            None => Err(Refusal::Spared(format!(
                "process {pid} is no forbidden tunnel program any more"
            ))),
        };
        forbidden::end(Judged { pid: *pid, start }, proc_root, judge)
    };
    let log = |line: &str| {
        // A closed output takes nothing from what was done.
        drop(output::write(&format!("{NAME}: {line}\n")));
    };
    let (ended, _) = forbidden::act(config.mode, RULE, found, end_one, log);
    ended
        .into_iter()
        .map(|item| ended_labels(item.user, item.thing.2))
        .collect()
}
