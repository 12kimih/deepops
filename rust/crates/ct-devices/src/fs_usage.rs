//! fs-usage: what each Slurm job, each login and each service on this host asks of its network
//! and parallel filesystems, by filesystem and operation, measured in the kernel's VFS.
//!
//! The role's bpftrace program keys its counts by the cgroup a task runs in, at a job's level,
//! and prints its totals every 30 seconds. They are what processes ask: a read the client
//! serves from its cache counts as one the server answered. Every series is a counter that
//! never goes back while the host is up: the totals of a program that stopped are kept and
//! added to the next one's, which is started again whenever a map nears its bound on keys (the
//! keys of jobs that ended stay in its maps until then). When it stops for good the textfile
//! goes: no series is better than a frozen one.

mod host;
mod source;
mod tally;
mod text;

use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, signals, time};
use ct_text::Json;
use ct_text::json::{self, Style, dumps};
use ct_text::number::float;
use ct_text::text::of_file;

use crate::io_usage::make_parent;
use crate::probe::{Asked, Probe, STALL};
use crate::said::unforeseen;
use host::{Host, Mounts};
use tally::{Counts, Tally};

const NAME: &str = "fs-usage";
const USAGE: &str = "    fs-usage CONFIG.json            run the probe, write the textfile every print, until stopped
    fs-usage CONFIG.json --once N   run it N seconds and print the totals as JSON";
/// The superblock magic of each filesystem type (`s_magic`): include/uapi/linux/magic.h, and
/// the clients' own for gpfs and lustre.
const MAGIC: [(&str, u32); 8] = [
    ("nfs", 0x6969),
    ("nfs4", 0x6969),
    ("gpfs", 0x4750_4653),
    ("lustre", 0x0bd0_0bd0),
    ("ceph", 0x00c3_6400),
    ("cifs", 0xff53_4d42),
    ("smb3", 0xfe53_4d42),
    ("9p", 0x0102_1997),
];
/// The program compares a superblock's magic with so many of its parameters.
const MAGIC_SLOTS: usize = 6;
/// Past so many keys in a map the program is started again: three quarters of its own bound,
/// 8192.
const RESTART_AT: usize = 6144;
/// How long the series of a cgroup that went stay, with its final totals.
const GRACE: i64 = 600;

pub(crate) fn main(words: &[String]) -> ExitCode {
    let Some(asked) = Asked::read(words) else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        let done = match asked {
            Asked::Daemon(path) => watch(&Config::load(path)?),
            Asked::Once(path, seconds) => once(&Config::load(path)?, seconds),
        };
        match done {
            // The service manager's stop is an end like any other.
            Err(Failure::Stopped { signal: 15 }) => Ok(OK),
            done => done.map_err(|failure| unforeseen(NAME, failure)),
        }
    })
}

struct Config {
    bpftrace: String,
    program: String,
    textfile: String,
    /// Where the totals are kept from one start of this to the next.
    state_file: String,
    /// The types of the filesystems that are watched.
    filesystems: Vec<String>,
    host: Host,
    mountinfo: String,
    stall_seconds: i64,
    grace_seconds: i64,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[
                    ("bpftrace", Kind::Text),
                    ("program", Kind::Text),
                    ("textfile", Kind::Text),
                    ("state_file", Kind::Text),
                    ("filesystems", Kind::List),
                ],
                optional: &[
                    ("cgroup_root", Kind::Text),
                    ("proc_root", Kind::Text),
                    ("mountinfo", Kind::Text),
                    ("scontrol", Kind::Text),
                    ("squeue", Kind::Text),
                    ("stall_seconds", Kind::Whole),
                    ("grace_seconds", Kind::Whole),
                ],
                retired: &[],
            },
        )?;
        let config = Json::Map(config);
        let wrong = |what: &str| Failure::CannotRun(format!("{path}: {what}"));
        let listed = config.get("filesystems").items();
        let known = |kind: &&Json| magic(kind.text()).is_some();
        let unknown: Vec<Json> = listed.iter().filter(|kind| !known(kind)).cloned().collect();
        if !unknown.is_empty() || listed.is_empty() {
            let mut kinds = MAGIC.map(|(kind, _)| kind);
            kinds.sort_unstable();
            return Err(wrong(&format!(
                "filesystems are types of {}, not {}",
                kinds.join(", "),
                Json::List(unknown).repr()
            )));
        }
        let text = |key| config.get(key).text().to_owned();
        let or = |key, usual: &str| config.get(key).as_str().unwrap_or(usual).to_owned();
        let config = Config {
            bpftrace: text("bpftrace"),
            program: text("program"),
            textfile: text("textfile"),
            state_file: text("state_file"),
            filesystems: listed.iter().map(|kind| kind.text().to_owned()).collect(),
            host: Host {
                cgroup_root: or("cgroup_root", "/sys/fs/cgroup"),
                proc_root: or("proc_root", "/proc"),
                scontrol: or("scontrol", "scontrol"),
                squeue: or("squeue", "squeue"),
            },
            mountinfo: or("mountinfo", "/proc/self/mountinfo"),
            stall_seconds: config.get("stall_seconds").as_int().unwrap_or(STALL),
            grace_seconds: config.get("grace_seconds").as_int().unwrap_or(GRACE),
        };
        if config.magics().len() > MAGIC_SLOTS {
            return Err(wrong(&format!(
                "the program watches at most {MAGIC_SLOTS} kinds of filesystem"
            )));
        }
        Ok(config)
    }

    /// The magics of the watched filesystems, each once, in their order.
    fn magics(&self) -> Vec<String> {
        let mut found: Vec<String> = Vec::new();
        for magic in self.filesystems.iter().filter_map(|kind| magic(kind)) {
            let magic = magic.to_string();
            if !found.contains(&magic) {
                found.push(magic);
            }
        }
        found
    }

    fn probe(&self, level: &str, magics: &[String]) -> Result<Probe, Failure> {
        let arguments = [self.program.as_str(), level].into_iter();
        let arguments: Vec<&str> = arguments.chain(magics.iter().map(String::as_str)).collect();
        Probe::start(NAME, &self.bpftrace, &arguments, self.stall_seconds)
    }

    fn save(&self, tally: &Tally) -> Result<(), Failure> {
        let path = Path::new(&self.state_file);
        make_parent(path)?;
        files::write_atomic(path, &dumps(&tally.json(), Style::default()), 0o600)
    }
}

fn magic(kind: &str) -> Option<u32> {
    let known = MAGIC.iter().find(|(own, _)| *own == kind);
    known.map(|&(_, magic)| magic)
}

/// What a look at a print says of the program: read on, or start it again.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum After {
    Next,
    Full,
}

/// Takes one print into the tally.
fn take(config: &Config, print: &[String], tally: &mut Tally) -> Result<After, Failure> {
    let counts = Counts::of(print);
    let full = counts.fullest() >= RESTART_AT;
    let now = time::now();
    let cgroups = config.host.cgroups();
    let mounts = Mounts::read(Path::new(&config.mountinfo), &config.filesystems);
    tally.update(counts, &cgroups, mounts, &config.host, now)?;
    tally.expire(now, config.grace_seconds);
    Ok(if full { After::Full } else { After::Next })
}

fn say_full() {
    output::say(&format!(
        "{NAME}: a map holds {RESTART_AT} keys or more: started again"
    ));
}

fn stoppable() -> Result<(), Failure> {
    signals::catch_terminate().map_err(|error| Failure::File { path: None, error })
}

/// Writes the counts at every print until the program ends or this is stopped; what was counted
/// is kept either way.
fn watch(config: &Config) -> Result<u8, Failure> {
    let mut tally = Tally::of(&load(Path::new(&config.state_file)));
    let done = write_each(config, &mut tally);
    tally.end_run();
    config.save(&tally)?;
    match fs::remove_file(&config.textfile) {
        Err(error) if error.kind() != ErrorKind::NotFound => {
            return Err(Failure::file(&config.textfile, error));
        }
        _ => {}
    }
    Err(done)
}

/// The state an earlier run left; nothing where it is not there or is damaged.
fn load(path: &Path) -> Json {
    let text = fs::read(path).ok().and_then(|bytes| of_file(bytes).ok());
    text.and_then(|text| json::parse(&text).ok())
        .unwrap_or_default()
}

/// Never ends but by a failure.
fn write_each(config: &Config, tally: &mut Tally) -> Failure {
    let mut each = || -> Result<(), Failure> {
        stoppable()?;
        let (level, magics) = (config.host.job_level(), config.magics());
        loop {
            let mut probe = config.probe(&level, &magics)?;
            loop {
                let print = probe.next_print()?;
                let after = take(config, &print, tally)?;
                let text = text::textfile(tally);
                files::write_textfile(Path::new(&config.textfile), &text, None)?;
                config.save(tally)?;
                if after == After::Full {
                    break;
                }
            }
            drop(probe);
            say_full();
            tally.end_run();
        }
    };
    each().err().unwrap_or(Failure::Closed)
}

/// Prints the totals after so many seconds, as JSON.
fn once(config: &Config, seconds: i64) -> Result<u8, Failure> {
    let mut tally = Tally::default();
    stoppable()?;
    let (level, magics) = (config.host.job_level(), config.magics());
    let started = time::now();
    'runs: loop {
        let mut probe = config.probe(&level, &magics)?;
        loop {
            let print = probe.next_print()?;
            let after = take(config, &print, &mut tally)?;
            if time::now() - started >= float(seconds) {
                break 'runs;
            }
            if after == After::Full {
                break;
            }
        }
        drop(probe);
        say_full();
        tally.end_run();
    }
    let style = Style {
        indent: Some(1),
        ..Style::default()
    };
    let report = text::report(&tally, &level, &magics);
    output::write(&(dumps(&report, style) + "\n"))?;
    Ok(OK)
}
