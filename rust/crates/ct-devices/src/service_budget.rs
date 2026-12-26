//! service-budget: the one slice every service of deepops' own runs in gets the CPUs the host
//! keeps for its system and at most the memory it keeps.
//!
//! So none of them, leaking or in a loop, takes from jobs or people what the host gave them. On
//! a compute node the figures are what slurmd applied to itself before it told systemd it is
//! ready: the `cpuset.cpus` and `memory.max` of its own cgroup. With --off-spec
//! (TaskPluginParam=SlurmdOffSpec) slurmd runs on every other online CPU, so the reserve's are
//! the ones it leaves out. On a host people log in to [`crate::login_reserve`] calls [`apply`].

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::output;
use ct_text::number::parse_int;
use ct_text::text::{all_digits, lines, strip};

use crate::said::died;
use crate::{cpu_list, systemctl};

const NAME: &str = "service-budget";
const CGROUP: &str = "/sys/fs/cgroup";
const ONLINE: &str = "/sys/devices/system/cpu/online";
const SLURMD: &str = "slurmd.service";

pub(crate) fn main(words: &[String]) -> ExitCode {
    let (flags, units): (Vec<&str>, Vec<&str>) = words
        .iter()
        .map(String::as_str)
        .partition(|word| word.starts_with("--"));
    let flags: BTreeSet<&str> = flags.into_iter().collect();
    let known = ["--slurmd", "--release", "--off-spec", "--dry-run"];
    let release = flags.contains("--release");
    let [slice] = units.as_slice() else {
        return usage();
    };
    if slice.strip_suffix(".slice").is_none()
        || release == flags.contains("--slurmd")
        || flags.iter().any(|flag| !known.contains(flag))
    {
        return usage();
    }
    run_main(NAME, || {
        let reserve = if release {
            Reserve::none()
        } else if let Some(cgroup) = slurmd_cgroup()? {
            slurmd_reserve(&cgroup, flags.contains("--off-spec"))?
        } else {
            output::write(&format!(
                "{NAME}: {SLURMD} is not running; {slice} left as it is\n"
            ))?;
            return Ok(OK);
        };
        let said = reserve.settings().join(" ");
        output::write(&format!("{NAME}: {slice} {said}\n"))?;
        if !flags.contains("--dry-run") {
            apply(NAME, slice, &reserve)?;
        }
        Ok(OK)
    })
}

fn usage() -> ExitCode {
    output::say("usage: service-budget SLICE --slurmd [--off-spec] | --release [--dry-run]");
    ExitCode::from(CANNOT_RUN)
}

/// What a host keeps for its system.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Reserve {
    /// A kernel CPU list; "" is every CPU, None leaves them as they are.
    pub(crate) cpus: Option<String>,
    /// In bytes; 0 is no bound.
    pub(crate) memory: i64,
}

impl Reserve {
    /// Nothing kept: a slice of it has no bound.
    pub(crate) fn none() -> Self {
        Reserve {
            cpus: Some(String::new()),
            memory: 0,
        }
    }

    /// The properties of the slice they are.
    pub(crate) fn settings(&self) -> Vec<String> {
        let memory = match self.memory {
            0 => "infinity".to_owned(),
            bytes => bytes.to_string(),
        };
        let cpus = self.cpus.as_ref().map(|cpus| format!("AllowedCPUs={cpus}"));
        cpus.into_iter()
            .chain([format!("MemoryMax={memory}")])
            .collect()
    }
}

/// Bounds a slice to what the host keeps, for this boot.
pub(crate) fn apply(name: &str, slice: &str, reserve: &Reserve) -> Result<(), Failure> {
    let settings = reserve.settings();
    let settings: Vec<&str> = settings.iter().map(String::as_str).collect();
    systemctl::set(name, slice, &settings)
}

fn read(path: &Path) -> Result<String, Failure> {
    let text = fs::read_to_string(path).map_err(|error| Failure::file(path, error))?;
    Ok(strip(&text).to_owned())
}

/// The directory of slurmd's own cgroup, from its main process; None while it does not run.
fn slurmd_cgroup() -> Result<Option<PathBuf>, Failure> {
    let shown = systemctl::ask(NAME, &["show", "--property=MainPID", "--value", SLURMD])?;
    let pid = strip(&shown);
    if !all_digits(pid) || pid == "0" {
        return Ok(None);
    }
    let text = read(Path::new(&format!("/proc/{pid}/cgroup")))?;
    let own = lines(&text)
        .into_iter()
        .find_map(|line| line.strip_prefix("0::"));
    Ok(own.map(|path| Path::new(CGROUP).join(path.trim_start_matches('/'))))
}

/// What slurmd keeps itself to in its cgroup; nothing where it keeps itself to none.
fn slurmd_reserve(cgroup: &Path, off_spec: bool) -> Result<Reserve, Failure> {
    let mut cpus = read(&cgroup.join("cpuset.cpus"))?;
    let memory = read(&cgroup.join("memory.max"))?;
    if off_spec && !cpus.is_empty() {
        let online = read(Path::new(ONLINE))?;
        let listed = |text: &str| cpu_list::parse(text).map_err(|why| died(NAME, &why));
        let left = &listed(&online)? - &listed(&cpus)?;
        cpus = cpu_list::shortest(left);
    }
    Ok(Reserve {
        cpus: Some(cpus),
        // "max" where nothing bounds it.
        memory: parse_int(&memory)
            .filter(|_| all_digits(&memory))
            .unwrap_or(0),
    })
}
