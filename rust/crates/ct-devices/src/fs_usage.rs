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
use ct_sys::kept::{self, Reader};
use ct_sys::{files, output, signals, time};
use ct_text::Json;
use ct_text::json::{Style, dumps};
use ct_text::number::float;
use indexmap::IndexMap;

use crate::io_usage::make_parent;
use crate::probe::{Asked, Probe, Silence};
use host::{Host, Mounts};
use tally::{Counts, Row, Tally};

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
            done => done,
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
    stall: Silence,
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
        let filesystems: Vec<String> = listed.iter().map(|kind| kind.text().to_owned()).collect();
        if magics(&filesystems).len() > MAGIC_SLOTS {
            return Err(wrong(&format!(
                "the program watches at most {MAGIC_SLOTS} kinds of filesystem"
            )));
        }
        Ok(Config {
            bpftrace: text("bpftrace"),
            program: text("program"),
            textfile: text("textfile"),
            state_file: text("state_file"),
            filesystems,
            host: Host {
                cgroup_root: or("cgroup_root", "/sys/fs/cgroup"),
                proc_root: or("proc_root", "/proc"),
                scontrol: or("scontrol", "scontrol"),
                squeue: or("squeue", "squeue"),
            },
            mountinfo: or("mountinfo", "/proc/self/mountinfo"),
            stall: Silence::of(path, &config)?,
            grace_seconds: config.get("grace_seconds").as_int().unwrap_or(GRACE),
        })
    }

    fn probe(&self, level: &str, magics: &[String]) -> Result<Probe, Failure> {
        let arguments = [self.program.as_str(), level].into_iter();
        let arguments: Vec<&str> = arguments.chain(magics.iter().map(String::as_str)).collect();
        Probe::start(NAME, &self.bpftrace, &arguments, self.stall)
    }

    fn save(&self, tally: &Tally, totals: &IndexMap<String, Row>) -> Result<(), Failure> {
        let path = Path::new(&self.state_file);
        make_parent(path)?;
        files::write_atomic(path, &dumps(&tally.json(totals), Style::default()), 0o600)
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

/// Takes one print into the tally; what comes after it, and the totals now.
fn take(
    config: &Config,
    print: &[String],
    tally: &mut Tally,
) -> Result<(After, IndexMap<String, Row>), Failure> {
    let counts = Counts::of(print);
    let full = counts.fullest() >= RESTART_AT;
    let now = time::now();
    let cgroups = config.host.cgroups();
    let mounts = Mounts::read(Path::new(&config.mountinfo), &config.filesystems);
    tally.update(counts, &cgroups, mounts, &config.host, now)?;
    let totals = tally.expire(now, config.grace_seconds);
    Ok((if full { After::Full } else { After::Next }, totals))
}

fn say_full() {
    output::say(&format!(
        "{NAME}: a map holds {RESTART_AT} keys or more: started again"
    ));
}

fn stoppable() -> Result<(), Failure> {
    signals::catch_terminate().map_err(|error| Failure::File { path: None, error })
}

/// Writes the counts at every print until the program ends or this is stopped. What was counted is
/// saved before it is shown, so a run that was killed, or whose disk is full, never showed more
/// than the next one begins with: a counter that goes back reads as new traffic. Whatever ended
/// it, the textfile goes.
fn watch(config: &Config) -> Result<u8, Failure> {
    let ended = count(config);
    match fs::remove_file(&config.textfile) {
        Err(error) if error.kind() != ErrorKind::NotFound => {
            Err(Failure::file(&config.textfile, error))
        }
        _ => ended,
    }
}

/// Counts from what an earlier run left, and leaves the next one what there is by the end.
fn count(config: &Config) -> Result<u8, Failure> {
    let path = Path::new(&config.state_file);
    let state = kept::read(path, NAME, "every count begins at 0", Reader::Holding)?;
    let mut tally = Tally::of(&Json::Map(state.unwrap_or_default()));
    let done = write_each(config, &mut tally);
    tally.end_run();
    config.save(&tally, &tally.totals())?;
    Err(done)
}

/// The magics of the watched filesystems, each once, in their order.
fn magics(filesystems: &[String]) -> Vec<String> {
    let mut found: Vec<String> = Vec::new();
    for magic in filesystems.iter().filter_map(|kind| magic(kind)) {
        let magic = magic.to_string();
        if !found.contains(&magic) {
            found.push(magic);
        }
    }
    found
}

/// Never ends but by a failure.
fn write_each(config: &Config, tally: &mut Tally) -> Failure {
    let mut each = || -> Result<(), Failure> {
        stoppable()?;
        let (level, magics) = (config.host.job_level(), magics(&config.filesystems));
        loop {
            let mut probe = config.probe(&level, &magics)?;
            loop {
                let print = probe.next_print()?;
                let (after, totals) = take(config, &print, tally)?;
                config.save(tally, &totals)?;
                let text = text::textfile(tally, totals);
                files::write_textfile(Path::new(&config.textfile), &text, None)?;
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
    let (level, magics) = (config.host.job_level(), magics(&config.filesystems));
    let started = time::now();
    let totals = 'runs: loop {
        let mut probe = config.probe(&level, &magics)?;
        loop {
            let print = probe.next_print()?;
            let (after, totals) = take(config, &print, &mut tally)?;
            if time::now() - started >= float(seconds) {
                break 'runs totals;
            }
            if after == After::Full {
                break;
            }
        }
        drop(probe);
        say_full();
        tally.end_run();
    };
    let style = Style {
        indent: Some(1),
        ..Style::default()
    };
    let report = text::report(&tally, totals, &level, &magics);
    output::write(&(dumps(&report, style) + "\n"))?;
    Ok(OK)
}
