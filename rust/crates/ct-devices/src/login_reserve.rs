//! login-reserve: CPUs and memory of a host people log in to kept for its system, as Slurm keeps
//! cores and memory of a compute node from jobs.
//!
//! CPUs are whole cores, the last of each socket in turn, on which no person's processes run
//! (user.slice's `AllowedCPUs`). Memory is what the system's services keep when it runs short
//! (each claims it for itself: [`claim`]), and the rest is the most everyone's processes hold
//! together: one person's runaway process is killed inside user.slice and the system goes on. A
//! host on which the figures would leave people less than half is refused and keeps nothing,
//! rather than a figure quietly changed here. Where the CPUs cannot be read the memory is kept all
//! the same, whose CPUs are whose stays as it is, and the run fails with why. Everything is set for this boot alone, each run
//! setting all, so a figure turned to 0 gives its share back.

use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::io::{self, ErrorKind};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::run_main;
use ct_slurm::sizes;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output};
use ct_text::text::{all_digits, lines, words as split_words};

use crate::said::{died, integer};
use crate::service_budget::{self, Reserve};
use crate::{cpu_list, systemctl};

const NAME: &str = "login-reserve";
/// What people keep at least: one part in so many of the host's CPUs, and of its memory.
const SHARE: i64 = 2;
/// Each service's own claim to the memory kept, a drop-in of every service. A slice's `MemoryMin`
/// protects what its children claim of it; what none claims goes to them by what they use, and
/// a job of Slurm's is a child of system.slice too. A service claims up to the whole of it, all
/// of them together no more.
const SERVICES: &str = "/run/systemd/system/service.d/50-system-reserve.conf";

/// A path that a variable may put elsewhere.
fn place(variable: &str, usual: &str) -> PathBuf {
    env::var_os(variable).map_or_else(|| PathBuf::from(usual), PathBuf::from)
}

/// What the command line asks for.
struct Asked {
    cpus: i64,
    memory: i64,
    no_swap: bool,
    dry: bool,
    /// The slice of deepops' own services, which share what the host keeps.
    budget: Option<String>,
}

impl Asked {
    fn read(words: &[String]) -> Option<Self> {
        let on = |flag: &str| words.iter().any(|word| word == flag);
        let (dry, no_swap) = (on("--dry-run"), on("--no-swap"));
        let mut left: Vec<&str> = words
            .iter()
            .map(String::as_str)
            .filter(|word| !["--dry-run", "--no-swap"].contains(word))
            .collect();
        let budget = left.iter().position(|word| *word == "--budget").map(|at| {
            let taken: Vec<&str> = left.drain(at..left.len().min(at + 2)).collect();
            taken.get(1).copied().unwrap_or_default().to_owned()
        });
        if budget
            .as_ref()
            .is_some_and(|slice| slice.strip_suffix(".slice").is_none())
        {
            return None;
        }
        let [cpus, memory] = left.as_slice() else {
            return None;
        };
        Some(Asked {
            cpus: integer(cpus).ok().filter(|_| all_digits(cpus))?,
            memory: sizes::form("systemd")?.parse(memory).ok()?,
            no_swap,
            dry,
            budget,
        })
    }
}

pub(crate) fn main(words: &[String]) -> ExitCode {
    let Some(asked) = Asked::read(words) else {
        output::say("usage: login-reserve CPUS MEMORY [--no-swap] [--budget SLICE] [--dry-run]");
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || run(&asked))
}

fn run(asked: &Asked) -> Result<u8, Failure> {
    let (mut unread, mut kept, mut left) = (None, Core::new(), Core::new());
    if asked.cpus > 0 {
        match cores() {
            Ok(sockets) => (kept, left) = plan(sockets, asked.cpus),
            Err(failure @ Failure::File { .. }) => unread = Some(failure),
            Err(failure) => return Err(failure),
        }
    }
    let count = |cpus: &BTreeSet<i64>| i64::try_from(cpus.len()).unwrap_or(i64::MAX);
    let total = mem_total()?;
    let (memory, every) = (asked.memory, count(&kept) + count(&left));
    let too_few = SHARE * count(&left) < every;
    if too_few || (total - memory).saturating_mul(SHARE) < total {
        if !asked.dry {
            Slices::none().set(asked)?;
        }
        return Err(Failure::CannotRun(format!(
            "{} CPUs and {memory} bytes of memory would leave people less than half of this host's {every} CPUs or {total} bytes: nothing kept; set cluster_tools_system_reserve for this host",
            count(&kept)
        )));
    }
    let slices = Slices {
        people_cpus: match &unread {
            Some(_) => None,
            None if kept.is_empty() => Some(String::new()),
            None => Some(cpu_list::shortest(left.iter().copied())),
        },
        people_memory: (memory != 0).then_some(total - memory),
        reserve: Reserve {
            cpus: unread.is_none().then(|| cpu_list::shortest(kept)),
            memory,
        },
    };
    output::write(&format!("{NAME}: {}\n", slices.said(asked)))?;
    if !asked.dry {
        slices.set(asked)?;
    }
    match unread {
        Some(why) => Err(Failure::CannotRun(format!(
            "{why}: no CPU could be kept for the system"
        ))),
        None => Ok(OK),
    }
}

/// A core: its online CPUs.
type Core = BTreeSet<i64>;

/// The cores of each socket, by the numbers of their CPUs. A CPU without topology (offline, or
/// gone) counts in none; a host has one that counts, so none at all, or a directory that cannot
/// be read, is an error. lscpu's labels change with its version; sysfs' names do not.
fn cores() -> Result<Vec<Vec<Core>>, Failure> {
    let root = place("SYSFS_CPU", "/sys/devices/system/cpu");
    let listed = root.join("online");
    let online = match fs::read_to_string(&listed) {
        // A kernel without the list, or no sysfs at all: the CPUs say it themselves.
        Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => {
            None
        }
        Err(error) => return Err(Failure::file(&listed, error)),
        Ok(text) => Some(cpu_list::parse(&text).map_err(|why| died(NAME, &why))?),
    };
    let mut sockets: BTreeMap<i64, BTreeSet<Vec<i64>>> = BTreeMap::new();
    let unread = |error| Failure::file(&root, error);
    for entry in fs::read_dir(&root).map_err(unread)? {
        let entry = entry.map_err(unread)?;
        let name = entry.file_name().to_string_lossy().into_owned();
        let digits =
            |number: &&str| !number.is_empty() && number.bytes().all(|byte| byte.is_ascii_digit());
        let Some(number) = name.strip_prefix("cpu").filter(digits) else {
            continue;
        };
        let cpu = integer(number).map_err(|why| died(NAME, &why))?;
        if online.as_ref().is_some_and(|online| !online.contains(&cpu)) {
            continue;
        }
        let Some((socket, mut core)) = topology(&entry.path().join("topology")) else {
            continue;
        };
        if let Some(online) = &online {
            core.retain(|cpu| online.contains(cpu));
        }
        // In order, so that the cores of a socket are by their first CPUs.
        sockets
            .entry(socket)
            .or_default()
            .insert(core.into_iter().collect());
    }
    if sockets.is_empty() {
        let why = io::Error::other("no CPU's socket and core can be read");
        return Err(unread(why));
    }
    let ordered = |cores: BTreeSet<Vec<i64>>| cores.into_iter().map(Core::from_iter).collect();
    Ok(sockets.into_values().map(ordered).collect())
}

/// The socket of a CPU and the CPUs of its core; None where sysfs does not say.
fn topology(directory: &Path) -> Option<(i64, Core)> {
    let mut siblings = directory.join("core_cpus_list");
    if !siblings.is_file() {
        // An older kernel's name of it.
        siblings = directory.join("thread_siblings_list");
    }
    let socket = fs::read_to_string(directory.join("physical_package_id")).ok()?;
    let core = fs::read_to_string(siblings).ok()?;
    Some((integer(&socket).ok()?, cpu_list::parse(&core).ok()?))
}

/// The CPUs kept for the system, whole cores taken from the end of each socket in turn until
/// there are as many as wanted (or no more), and the CPUs left to people.
fn plan(mut sockets: Vec<Vec<Core>>, want: i64) -> (Core, Core) {
    let mut left: Core = sockets.iter().flatten().flatten().copied().collect();
    let mut kept = Core::new();
    let want = usize::try_from(want).unwrap_or(usize::MAX);
    while kept.len() < want && sockets.iter().any(|cores| !cores.is_empty()) {
        for cores in &mut sockets {
            if kept.len() < want {
                kept.extend(cores.pop().into_iter().flatten());
            }
        }
    }
    left.retain(|cpu| !kept.contains(cpu));
    (kept, left)
}

/// The host's memory in bytes.
fn mem_total() -> Result<i64, Failure> {
    let path = place("MEMINFO", "/proc/meminfo");
    let text = fs::read_to_string(&path).map_err(|error| Failure::file(&path, error))?;
    let line = lines(&text)
        .into_iter()
        .find(|line| line.starts_with("MemTotal:"));
    let figure = line
        .ok_or_else(|| "no MemTotal in /proc/meminfo".to_owned())
        .and_then(|line| {
            let word = split_words(line).get(1).copied();
            integer(word.ok_or("list index out of range")?)
        });
    // In kB, which are KiB.
    Ok(figure.map_err(|why| died(NAME, &why))? * 1024)
}

/// What the slices are set to.
#[derive(Debug)]
struct Slices {
    /// "" is every CPU; None leaves them as they are.
    people_cpus: Option<String>,
    /// None is no limit.
    people_memory: Option<i64>,
    reserve: Reserve,
}

impl Slices {
    /// Nothing kept.
    fn none() -> Self {
        Slices {
            people_cpus: Some(String::new()),
            people_memory: None,
            reserve: Reserve::none(),
        }
    }

    fn said(&self, asked: &Asked) -> String {
        let reserve = &self.reserve;
        let mut said = vec![
            match (&reserve.cpus, &self.people_cpus) {
                (Some(kept), Some(people)) if !kept.is_empty() => {
                    format!("kept for the system {kept}; people's slices run on {people}")
                }
                (Some(_), _) => "no CPU kept".to_owned(),
                (None, _) => "the CPUs left as they are".to_owned(),
            },
            format!(
                "; memory kept for the system's services {} bytes",
                reserve.memory
            ),
        ];
        if let Some(bytes) = self.people_memory {
            said.push(format!(
                ", everyone's processes together at most {bytes} bytes"
            ));
        }
        if asked.no_swap {
            said.push(", which never swap".to_owned());
        }
        if let Some(slice) = &asked.budget {
            let settings = reserve.settings().join(" ");
            said.push(format!("; deepops' services ({slice}) {settings}"));
        }
        said.concat()
    }

    /// Sets people's CPUs and memory, whether they swap (a process at the limit is killed at
    /// once rather than slowing the host), and what the system keeps.
    fn set(&self, asked: &Asked) -> Result<(), Failure> {
        let set = |unit: &str, setting: String| systemctl::set(NAME, unit, &[&setting]);
        // Empty is systemd's default.
        let kept = match self.reserve.memory {
            0 => String::new(),
            bytes => bytes.to_string(),
        };
        if let Some(slice) = &asked.budget {
            service_budget::apply(NAME, slice, &self.reserve)?;
            set(slice, format!("MemoryMin={kept}"))?;
        }
        let endless = || "infinity".to_owned();
        let people = self
            .people_memory
            .map_or_else(endless, |bytes| bytes.to_string());
        let swap = if asked.no_swap { "0" } else { "infinity" };
        if let Some(cpus) = &self.people_cpus {
            set("user.slice", format!("AllowedCPUs={cpus}"))?;
        }
        set("system.slice", format!("MemoryMin={kept}"))?;
        set("user.slice", format!("MemoryMax={people}"))?;
        set("user.slice", format!("MemorySwapMax={swap}"))?;
        claim(&kept)
    }
}

/// Every service's own claim to the memory kept, "" for none, read again by systemd where it
/// changed.
fn claim(memory: &str) -> Result<(), Failure> {
    let path = place("SERVICES", SERVICES);
    let failed = |error: io::Error| Failure::file(&path, error);
    let text = if memory.is_empty() {
        String::new()
    } else {
        format!(
            "# login-reserve: this service's claim to the memory kept\n[Service]\nMemoryMin={memory}\n"
        )
    };
    let there = if path.is_file() {
        fs::read_to_string(&path).map_err(failed)?
    } else {
        String::new()
    };
    if there == text {
        return Ok(());
    }
    if text.is_empty() {
        fs::remove_file(&path).map_err(failed)?;
    } else {
        if let Some(directory) = path.parent() {
            fs::create_dir_all(directory).map_err(|error| Failure::file(directory, error))?;
        }
        files::write_atomic(&path, &text, 0o644)?;
    }
    systemctl::act(NAME, &["daemon-reload"])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn whole_cores_are_kept_from_the_end_of_each_socket_in_turn() {
        let core = |cpus: [i64; 2]| Core::from(cpus);
        let sockets = vec![
            vec![core([0, 8]), core([1, 9])],
            vec![core([4, 12]), core([5, 13])],
        ];
        let (kept, left) = plan(sockets.clone(), 3);
        assert_eq!(kept, Core::from([1, 5, 9, 13]));
        assert_eq!(left, Core::from([0, 4, 8, 12]));
        assert!(plan(sockets, 99).1.is_empty());
    }
}
