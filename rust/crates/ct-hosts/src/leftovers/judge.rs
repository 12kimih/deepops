//! Which processes are leftovers, and why.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use ct_sys::time;
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number;

use super::editors::{editor_roots, is_editor};
use super::processes::{Process, Processes, tree};
use super::state::{Look, Moment, State};
use super::{Config, Kind};

/// The programs a terminal multiplexer's server and clients run.
const MULTIPLEXERS: [&str; 6] = ["tmux", "screen", "zellij", "abduco", "dtach", "mosh-server"];
/// A server none of whose clients runs on this host: its owner's last login counts.
const CLIENTLESS: &str = "mosh-server";
/// Slurm's clients that wait for a job: the job is the work.
const SLURM_CLIENTS: [&str; 4] = ["srun", "salloc", "sattach", "sbatch"];
/// What an SSH login runs as its owner: the session itself, never a leftover.
const SESSION: [&str; 2] = ["sshd", "sshd-session"];

/// Something left behind.
#[derive(Debug, Clone)]
pub(crate) struct Found<K = Kind> {
    pub(crate) kind: K,
    pub(crate) uid: i64,
    /// The process the rule names: a tree's top, a zombie's parent.
    pub(crate) top: Process,
    /// The processes it ends, the top first; none for a zombie or a stuck one.
    pub(crate) members: Vec<Process>,
    pub(crate) reason: String,
    pub(crate) count: usize,
}

/// A span as the record says it: 26h, 3d 2h, 45m.
fn span(seconds: f64) -> String {
    let minutes = number::truncate((seconds / 60.0).floor());
    let (days, minutes) = (minutes.div_euclid(1440), minutes.rem_euclid(1440));
    let (hours, minutes) = (minutes.div_euclid(60), minutes.rem_euclid(60));
    let parts = [
        (days != 0, format!("{days}d")),
        (hours != 0, format!("{hours}h")),
        (minutes != 0 && days == 0, format!("{minutes}m")),
    ];
    let said: Vec<String> = parts
        .into_iter()
        .filter(|(on, _)| *on)
        .map(|(_, part)| part)
        .collect();
    if said.is_empty() {
        "0m".to_owned()
    } else {
        said.join(" ")
    }
}

fn waits_for_a_job(members: &[&Process]) -> bool {
    members
        .iter()
        .any(|process| SLURM_CLIENTS.contains(&process.program()))
}

/// The host at this run, and what is known of its past.
struct Judge<'a> {
    config: &'a Config,
    all: &'a Processes,
    /// The people's login processes, by number, each in order.
    people: BTreeMap<u32, &'a Process>,
    now: f64,
    /// When each person was last seen, and each process's tree last busy.
    seen: HashMap<i64, f64>,
    looks: HashMap<u32, (f64, f64)>,
    taken: HashSet<u32>,
    found: Vec<Found>,
}

/// The leftovers among the processes. `present` is who has a login, None where logind did not
/// answer; the state is brought up to now for the next run.
pub(super) fn judge(
    config: &Config,
    all: &Processes,
    present: Option<&BTreeSet<i64>>,
    state: &mut State,
    now: f64,
) -> Vec<Found> {
    let (low, high) = config.people;
    let people: Vec<&Process> = all
        .values()
        .filter(|process| (low..=high).contains(&process.uid) && process.is_login())
        .collect();
    let uids: BTreeSet<i64> = people.iter().map(|process| process.uid).collect();
    let seen = presence(&uids, present, state, now);
    let servers = servers(&people, &seen, state, now);
    let looks = look(config, all, &people, state, now);
    let mut judge = Judge {
        config,
        all,
        people: people
            .iter()
            .map(|process| (process.pid, *process))
            .collect(),
        now,
        seen,
        looks,
        taken: HashSet::new(),
        found: Vec::new(),
    };
    judge.former(&uids);
    let editors = judge.editors(&uids);
    let kept = judge.kept(servers.iter().chain(&editors).copied());
    judge.stopped(&kept);
    judge.editors_left(&editors);
    judge.multiplexers_left(&servers, state);
    judge.idle(&kept);
    judge.zombies();
    judge.stuck();
    judge.found
}

/// When each person last had a login: now, where they have one.
fn presence(
    uids: &BTreeSet<i64>,
    present: Option<&BTreeSet<i64>>,
    state: &mut State,
    now: f64,
) -> HashMap<i64, f64> {
    state
        .seen
        .retain(|uid, _| number::parse_int(uid).is_some_and(|uid| uids.contains(&uid)));
    let mut seen = HashMap::new();
    for uid in uids {
        let here = present.is_none_or(|present| present.contains(uid));
        let moment = state
            .seen
            .entry(uid.to_string())
            .or_insert(Moment::Exact(now));
        if here {
            *moment = Moment::Exact(now);
        }
        seen.insert(*uid, moment.seconds());
    }
    seen
}

fn client_key(process: &Process) -> String {
    format!("{} {}", process.uid, process.program())
}

/// The multiplexers' servers (a process of one with no terminal); when the owner of each last
/// ran one of its clients (one with a terminal) is noted.
fn servers<'a>(
    people: &[&'a Process],
    seen: &HashMap<i64, f64>,
    state: &mut State,
    now: f64,
) -> Vec<&'a Process> {
    let multiplexed = people
        .iter()
        .filter(|process| MULTIPLEXERS.contains(&process.program()));
    let (servers, clients): (Vec<&Process>, Vec<&Process>) = multiplexed
        .copied()
        .partition(|process| process.terminal == 0);
    for client in clients {
        state.clients.insert(client_key(client), Moment::Exact(now));
    }
    for server in &servers {
        let key = client_key(server);
        if server.program() == CLIENTLESS {
            let last = seen.get(&server.uid).copied().unwrap_or(now);
            state.clients.insert(key, Moment::Exact(last));
        } else {
            state.clients.entry(key).or_insert(Moment::Exact(now));
        }
    }
    let live: HashSet<String> = servers.iter().map(|server| client_key(server)).collect();
    state.clients.retain(|key, _| live.contains(key));
    servers
}

/// Each tree's CPU against the last look, and how long each process is in its state: (last
/// busy, since when).
fn look(
    config: &Config,
    all: &Processes,
    people: &[&Process],
    state: &mut State,
    now: f64,
) -> HashMap<u32, (f64, f64)> {
    let moment = Moment::Exact(now);
    let mut looks = HashMap::new();
    let mut after = BTreeMap::new();
    for process in people {
        let last = state.processes.remove(&process.key()).unwrap_or_default();
        let cpu = tree(all, process)
            .iter()
            .map(|member| member.cpu)
            .sum::<f64>();
        let at = last.at.unwrap_or(now);
        let busy = match last.cpu {
            Some(before)
                if now > at && cpu - before <= config.thresholds.cpu / 100.0 * (now - at) =>
            {
                last.busy.unwrap_or(moment)
            }
            _ => moment,
        };
        let same = last.state.as_deref() == Some(process.state.as_str());
        let since = last.since.filter(|_| same).unwrap_or(moment);
        looks.insert(process.pid, (busy.seconds(), since.seconds()));
        after.insert(
            process.key(),
            Look {
                cpu: Some(cpu),
                at: Some(now),
                busy: Some(busy),
                since: Some(since),
                state: Some(process.state.clone()),
            },
        );
    }
    state.processes = after;
    looks
}

/// The day a login ended, where it has by today.
fn ended_login(uid: i64, ended_logins: &Map, today: &str) -> Option<String> {
    let day = ended_logins.get(&uid.to_string()).and_then(Json::as_str)?;
    (!day.is_empty() && day <= today).then(|| day.to_owned())
}

impl<'a> Judge<'a> {
    fn idle_for(&self, process: &Process) -> f64 {
        self.looks
            .get(&process.pid)
            .map_or(0.0, |(busy, _)| self.now - busy)
    }

    fn state_for(&self, process: &Process) -> f64 {
        self.looks
            .get(&process.pid)
            .map_or(0.0, |(_, since)| self.now - since)
    }

    fn away(&self, uid: i64) -> f64 {
        self.seen.get(&uid).map_or(0.0, |seen| self.now - seen)
    }

    fn tree(&self, top: &'a Process) -> Vec<&'a Process> {
        tree(self.all, top)
    }

    /// Notes what is left of the members once those of an earlier finding, the ones that are no
    /// person's login process and the sessions' own are out.
    fn add(&mut self, kind: Kind, top: &Process, members: &[&Process], reason: String) {
        let mut own = Vec::new();
        for member in members {
            let theirs =
                self.people.contains_key(&member.pid) && !SESSION.contains(&member.comm.as_str());
            if theirs && self.taken.insert(member.pid) {
                own.push((*member).clone());
            }
        }
        if !own.is_empty() {
            self.found.push(Found {
                kind,
                uid: top.uid,
                top: top.clone(),
                count: own.len(),
                members: own,
                reason,
            });
        }
    }

    /// Everything of someone whose login ended.
    fn former(&mut self, uids: &BTreeSet<i64>) {
        let today = time::day(time::local(number::truncate(self.now)));
        for &uid in uids {
            let Some(day) = ended_login(uid, &self.config.ended_logins, &today) else {
                continue;
            };
            for process in self.own_tops(|process| process.uid == uid) {
                let members = self.tree(process);
                self.add(
                    Kind::Former,
                    process,
                    &members,
                    format!("login ended {day}"),
                );
            }
        }
    }

    /// The processes a test holds for whose parent is none of the same person's of them.
    fn own_tops(&self, is_one: impl Fn(&Process) -> bool) -> Vec<&'a Process> {
        let ones = self
            .people
            .values()
            .copied()
            .filter(|process| is_one(process));
        ones.filter(|process| {
            let parent = self.people.get(&process.parent);
            !parent.is_some_and(|parent| parent.uid == process.uid && is_one(parent))
        })
        .collect()
    }

    /// The tops of the editors' and notebooks' servers.
    fn editors(&self, uids: &BTreeSet<i64>) -> Vec<&'a Process> {
        let roots: HashMap<i64, Vec<String>> =
            uids.iter().map(|&uid| (uid, editor_roots(uid))).collect();
        let of = |process: &Process| {
            roots
                .get(&process.uid)
                .map(Vec::as_slice)
                .unwrap_or_default()
        };
        let editors: BTreeMap<u32, &Process> = self
            .people
            .iter()
            .filter(|(_, process)| is_editor(process, of(process)))
            .map(|(pid, process)| (*pid, *process))
            .collect();
        let tops = editors
            .values()
            .filter(|process| !editors.contains_key(&process.parent));
        tops.copied().collect()
    }

    /// The trees people keep on purpose, and the shells of the same person that started each
    /// (an editor's launcher waits on it): no one's leftovers.
    fn kept<'t>(&self, tops: impl Iterator<Item = &'t Process>) -> HashSet<u32>
    where
        'a: 't,
    {
        let mut kept = HashSet::new();
        for top in tops {
            kept.extend(tree(self.all, top).iter().map(|member| member.pid));
            let mut up = self.people.get(&top.parent);
            while let Some(above) =
                up.filter(|above| above.uid == top.uid && kept.insert(above.pid))
            {
                up = self.people.get(&above.parent);
            }
        }
        kept
    }

    /// A process stopped for long, outside the trees kept on purpose: a job suspended in a
    /// multiplexer's pane is its session's, judged with it.
    fn stopped(&mut self, kept: &HashSet<u32>) {
        for process in self.people.values().copied().collect::<Vec<_>>() {
            let long = self.state_for(process) >= self.config.thresholds.stopped;
            if !kept.contains(&process.pid) && process.state == "T" && long {
                let reason = format!("stopped (state T) for {}", span(self.state_for(process)));
                self.add(Kind::Stopped, process, &[process], reason);
            }
        }
    }

    fn cpu_words(&self) -> String {
        let percent = number::general(self.config.thresholds.cpu, 6);
        format!("CPU under {percent}% of a core")
    }

    fn editors_left(&mut self, editors: &[&'a Process]) {
        for process in editors {
            let unused = self.away(process.uid).min(self.idle_for(process));
            let members = self.tree(process);
            if unused >= self.config.thresholds.ide && !waits_for_a_job(&members) {
                let reason = format!(
                    "editor or notebook server, no login of its owner and {} for {}",
                    self.cpu_words(),
                    span(unused)
                );
                self.add(Kind::Ide, process, &members, reason);
            }
        }
    }

    fn multiplexers_left(&mut self, servers: &[&'a Process], state: &State) {
        let mut servers = servers.to_vec();
        servers.sort_by_key(|process| process.pid);
        for process in servers {
            let last = state.clients.get(&client_key(process));
            let alone = last.map_or(0.0, |last| self.now - last.seconds());
            let unused = alone.min(self.idle_for(process));
            let members = self.tree(process);
            if unused >= self.config.thresholds.multiplexer && !waits_for_a_job(&members) {
                let what = if process.program() == CLIENTLESS {
                    "no login of its owner"
                } else {
                    "no client attached"
                };
                let reason = format!(
                    "{} server, {what} and {} for {}",
                    process.program(),
                    self.cpu_words(),
                    span(unused)
                );
                self.add(Kind::Multiplexer, process, &members, reason);
            }
        }
    }

    fn idle(&mut self, kept: &HashSet<u32>) {
        let loose = |process: &Process| !kept.contains(&process.pid) && !process.is_managed();
        for process in self.own_tops(loose) {
            let (away, idle) = (self.away(process.uid), self.idle_for(process));
            let members = self.tree(process);
            if away.min(idle) >= self.config.thresholds.idle && !waits_for_a_job(&members) {
                let reason = format!(
                    "no login of its owner for {}, under no multiplexer or editor, {} for {}",
                    span(away),
                    self.cpu_words(),
                    span(idle)
                );
                self.add(Kind::Idle, process, &members, reason);
            }
        }
    }

    /// By parent, each parent once.
    fn zombies(&mut self) {
        let mut unreaped: BTreeMap<u32, Vec<&Process>> = BTreeMap::new();
        // In the order the kernel lists them: the first says whose they are.
        for process in self
            .all
            .values()
            .filter(|process| self.people.contains_key(&process.pid))
        {
            if process.state == "Z" && self.state_for(process) >= self.config.thresholds.zombie {
                unreaped.entry(process.parent).or_default().push(process);
            }
        }
        for (pid, dead) in unreaped {
            let (Some(parent), Some(first)) = (self.all.get(&pid), dead.first()) else {
                continue;
            };
            let longest = dead
                .iter()
                .map(|process| self.state_for(process))
                .fold(0.0, f64::max);
            self.found.push(Found {
                kind: Kind::Zombie,
                uid: first.uid,
                top: parent.clone(),
                members: Vec::new(),
                reason: format!(
                    "{} exited process(es) unreaped by {} (pid {pid}) for {}",
                    dead.len(),
                    parent.comm,
                    span(longest)
                ),
                count: dead.len(),
            });
        }
    }

    fn stuck(&mut self) {
        for process in self.people.values() {
            let long = self.state_for(process);
            if process.state == "D" && long >= self.config.thresholds.stuck {
                self.found.push(Found {
                    kind: Kind::Stuck,
                    uid: process.uid,
                    top: (*process).clone(),
                    members: Vec::new(),
                    reason: format!("in uninterruptible sleep (state D) for {}", span(long)),
                    count: 1,
                });
            }
        }
    }
}
