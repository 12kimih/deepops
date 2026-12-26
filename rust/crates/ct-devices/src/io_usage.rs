//! io-usage: who does I/O on this node, by Slurm job, by login and by service, every minute.
//!
//! A job's figures are its processes' own (/proc/PID/io), summed under its cgroup: what they read
//! and write through system calls, which ranks jobs and is no disk's or wire's bytes, and what
//! of it missed the page cache. Its job id is what Slurm says of its processes, never read from
//! the cgroup's name. A login's and a service's are their cgroup's block I/O (io.stat), and
//! Storage Scale's come from its own monitor, since it does its I/O outside the kernel's
//! accounting. Counters never go back while a job lives ([`carry`]).

mod carry;
mod cgroups;
pub(crate) mod listpids;
mod processes;
mod scale;
mod text;

use std::fs;
use std::io;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output};
use ct_text::Json;
use ct_text::json::{Style, dumps};
use ct_text::text::of_file;

use crate::accounts::Logins;
use crate::said::{died, unforeseen};
use carry::Kept;
use text::Measured;

const NAME: &str = "io-usage";

pub(crate) fn main(words: &[String]) -> ExitCode {
    let [path] = words else {
        output::say("    io-usage CONFIG.json");
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        run(&Config::load(path)?).map_err(|failure| unforeseen(NAME, failure))
    })
}

struct Config {
    proc_root: String,
    cgroup_root: String,
    sys_root: String,
    /// The cgroups whose pressure is reported, below `cgroup_root`.
    slices: Vec<String>,
    textfile: String,
    /// Where each job's counters and id are kept from run to run.
    state_file: String,
    scontrol: String,
    /// The measured mounts whose local disk is named.
    mounts: Vec<String>,
    mmpmon: String,
    mmdiag: String,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[
                    ("proc_root", Kind::Text),
                    ("cgroup_root", Kind::Text),
                    ("sys_root", Kind::Text),
                    ("slices", Kind::List),
                    ("textfile", Kind::Text),
                    ("state_file", Kind::Text),
                ],
                optional: &[
                    ("scontrol", Kind::Text),
                    ("mounts", Kind::List),
                    ("mmpmon", Kind::Text),
                    ("mmdiag", Kind::Text),
                ],
                retired: &[],
            },
        )?;
        let config = Json::Map(config);
        let slices = config.get("slices").items().iter().map(|slice| {
            let path = slice.as_str().filter(|path| !path.is_empty());
            path.map(str::to_owned)
        });
        let slices: Option<Vec<String>> = slices.collect();
        let slices = slices
            .ok_or_else(|| Failure::CannotRun(format!("{path}: slices must be cgroup paths")))?;
        let text = |key| config.get(key).text().to_owned();
        let or = |key, usual: &str| config.get(key).as_str().unwrap_or(usual).to_owned();
        let mounts = config.get("mounts").items().iter();
        Ok(Config {
            proc_root: text("proc_root"),
            cgroup_root: text("cgroup_root"),
            sys_root: text("sys_root"),
            slices,
            textfile: text("textfile"),
            state_file: text("state_file"),
            scontrol: or("scontrol", "scontrol"),
            mounts: mounts.map(|mount| mount.text().to_owned()).collect(),
            mmpmon: or("mmpmon", scale::MMPMON),
            mmdiag: or("mmdiag", scale::MMDIAG),
        })
    }
}

/// The text of a file of /proc or of a cgroup; None for one that went meanwhile.
fn read(path: &Path) -> Result<Option<String>, Failure> {
    let Ok(bytes) = fs::read(path) else {
        return Ok(None);
    };
    // BUG(port): a program whose name is no UTF-8 fails the run for the whole node.
    of_file(bytes)
        .map(Some)
        .map_err(|error| died(NAME, &error.to_string()))
}

fn run(config: &Config) -> Result<u8, Failure> {
    let cgroup_root = Path::new(&config.cgroup_root);
    let sys = Path::new(&config.sys_root);
    let kept = Kept::load(Path::new(&config.state_file));
    let live = processes::all(Path::new(&config.proc_root))?;
    let any_job = live.values().any(|group| !group.is_login);
    // No job here: no Slurm to ask.
    let pids = if any_job {
        listpids::ask(&config.scontrol)?
    } else {
        None
    };
    let (counted, kept) = carry::carry(live, &kept, pids.as_ref());
    let disks = cgroups::device_mounts(&config.mounts, sys);
    let measured = Measured {
        logins: cgroups::logins(cgroup_root, sys)?,
        pressure: cgroups::pressure(cgroup_root, &config.slices)?,
        local: cgroups::jobs(cgroup_root, sys, &counted)?,
        services: cgroups::services(cgroup_root, sys, &disks)?,
        filesystems: scale::filesystems(&config.mmpmon)?,
        waiters: scale::waiters(&config.mmdiag)?,
        counted,
        disks,
    };
    let text = measured.text(&mut Logins::default());
    let state_file = Path::new(&config.state_file);
    make_parent(state_file)?;
    files::write_atomic(state_file, &dumps(&kept.json(), Style::default()), 0o600)?;
    files::write_textfile(Path::new(&config.textfile), &text, None)?;
    Ok(OK)
}

/// Makes the directory a file is to stand in.
pub(crate) fn make_parent(path: &Path) -> Result<(), Failure> {
    let failed = |path: &Path, error: io::Error| Failure::file(path, error);
    let whole = std::path::absolute(path).map_err(|error| failed(path, error))?;
    match whole.parent() {
        Some(parent) => fs::create_dir_all(parent).map_err(|error| failed(parent, error)),
        None => Ok(()),
    }
}
