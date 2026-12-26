//! `container-storage-gc`: remove users' container image stores from a node's local disk.
//!
//! Rootless podman and enroot keep one store per user on local disk, and nothing else ever
//! shrinks them. A user's whole store is removed when the roster records them as left, when
//! nothing in it was used for `unused_days` (judged only where the filesystem records reads),
//! or, least recently used first, while the filesystem is above `max_used_percent`; never while
//! the user runs one of the store's programs, looked at again just before each removal.
//!
//! What a store holds is moved into a trash directory first, then deleted without crossing a
//! mount. The directory itself stays: its parent may be one only root may write to, where the
//! user cannot make it again. Only the directory of a user who left goes too.
//!
//! On report it works out the same and says what it would remove, each store counted off the
//! fill by the space it holds, and removes nothing.

mod config;
mod store;

use std::collections::BTreeMap;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::line;
use ct_site::enforcement::Mode;
use ct_sys::exits::{AT_RISK, CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, procfs, shares, time};
use ct_text::number::{float, float_repr, round_to, truncate};
use ct_walk::{Clock, Known, clock_known};

use crate::host::{self, base};
use config::{Config, Source};
use store::{Store, Template, held, last_used, leftover_trash, used_ratio};

const NAME: &str = "container-storage-gc";
const PROC: &str = "/proc";
const LAST_SUCCESS: &str = "container_storage_gc_last_success_timestamp_seconds";

fn log(line: &str) {
    output::say(&format!("{NAME}: {line}"));
}

/// The names of the programs each user runs, every one a process goes by: its own, the one it
/// was started as and, for an interpreter, the script it runs (its first argument that is no
/// option: enroot is a bash script). An argument taken for a script by mistake only spares a
/// store.
#[derive(Debug, Default)]
struct Running(BTreeMap<i64, Vec<String>>);

impl Running {
    /// Every live process now; a zombie holds nothing open.
    fn now() -> Result<Self, Failure> {
        let proc_root = Path::new(PROC);
        let pids = procfs::pids(proc_root).map_err(|error| Failure::file(proc_root, error))?;
        let mut running = Running::default();
        for pid in pids {
            let status = host::of(proc_root, pid, "status").unwrap_or_default();
            let Some(uid) = procfs::uid(&status) else {
                continue;
            };
            let state = procfs::field(&status, "State").unwrap_or_default();
            if state.split_whitespace().next() == Some("Z") {
                continue;
            }
            let argv = host::of(proc_root, pid, "cmdline").unwrap_or_default();
            let mut words = argv.split('\0').filter(|word| !word.is_empty());
            let first = words.next();
            let script = words.find(|word| !word.starts_with('-'));
            let own = procfs::field(&status, "Name").unwrap_or_default();
            let names = [Some(own), first.map(base), script.map(base)];
            let names = names.into_iter().flatten().map(str::to_owned);
            running.0.entry(uid).or_default().extend(names);
        }
        Ok(running)
    }

    /// Whether a user runs one of a store's programs, by the start of its name.
    fn is_busy(&self, uid: i64, programs: &[String]) -> bool {
        let names = self.0.get(&uid).map(Vec::as_slice).unwrap_or_default();
        let runs = |name: &String| programs.iter().any(|program| name.starts_with(program));
        names.iter().any(runs)
    }

    fn has(&self, uid: i64) -> bool {
        self.0.contains_key(&uid)
    }
}

/// Why a store goes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Reason {
    Full,
    Left,
    Unused,
}

impl Reason {
    const ALL: [Reason; 3] = [Reason::Full, Reason::Left, Reason::Unused];

    fn name(self) -> &'static str {
        match self {
            Reason::Full => "full",
            Reason::Left => "left",
            Reason::Unused => "unused",
        }
    }
}

/// How a run goes about what it finds.
#[derive(Debug, Clone, Copy)]
struct Run {
    /// Works it out and removes nothing.
    looks: bool,
    mode: Mode,
    now: f64,
}

/// What a run did with the stores of one source.
#[derive(Debug, Default)]
struct Outcome {
    removed: BTreeMap<Reason, u64>,
    spared: u64,
    /// On report, the bytes the removals counted would have freed.
    freed: u64,
    /// Whether a removal failed.
    failed: bool,
}

impl Outcome {
    fn remove(&mut self, run: Run, store: &Store, reason: Reason) -> Result<(), Failure> {
        if run.looks {
            self.freed = self.freed.saturating_add(held(&store.path));
        } else if !store.remove(reason == Reason::Left, run.mode)? {
            self.failed = true;
            return Ok(());
        }
        *self.removed.entry(reason).or_default() += 1;
        Ok(())
    }
}

/// Collects the stores of one source.
fn collect(
    config: &Config,
    source: &Source,
    template: &Template,
    run: Run,
    running: &Running,
    known: &Known,
) -> Result<Outcome, Failure> {
    let mut out = Outcome::default();
    let verb = if run.looks {
        "would remove"
    } else {
        "removing"
    };
    let unused = float(config.unused_days) * 86400.0;
    // Where the filesystem records no reads the full disk's order goes by writes alone.
    let clock = if known.known {
        Clock::Access
    } else {
        Clock::Modification
    };
    let mut idle: Vec<(f64, Store)> = Vec::new();
    for store in template.stores(config.uid_min) {
        if running.is_busy(store.uid, &source.busy) {
            out.spared += 1;
            continue;
        }
        let left = config.left.contains(&store.uid);
        if !left && !store.holds_anything() {
            continue;
        }
        let used = last_used(&store.path, clock);
        let reason = if left {
            Reason::Left
        } else if known.known && run.now - used > unused {
            Reason::Unused
        } else {
            idle.push((used, store));
            continue;
        };
        let now = Running::now()?;
        if now.is_busy(store.uid, &source.busy) || (left && now.has(store.uid)) {
            out.spared += 1;
            continue;
        }
        log(&format!(
            "{}: {verb} {} ({})",
            source.name,
            store.path.display(),
            reason.name()
        ));
        out.remove(run, &store, reason)?;
    }
    idle.sort_by(|(used, a), (other, b)| used.total_cmp(other).then_with(|| a.cmp(b)));
    let limit = float(config.max_used_percent) / 100.0;
    for (_, store) in idle {
        if used_ratio(&template.parent, out.freed)? <= limit {
            break;
        }
        if Running::now()?.is_busy(store.uid, &source.busy) {
            out.spared += 1;
            continue;
        }
        log(&format!(
            "{}: {verb} {} (filesystem above {}%)",
            source.name,
            store.path.display(),
            config.max_used_percent
        ));
        out.remove(run, &store, Reason::Full)?;
    }
    Ok(out)
}

/// Collects every source's stores: the metric lines, and whether all went well.
fn collected(config: &Config, dry_run: bool, now: f64) -> Result<(Vec<String>, bool), Failure> {
    let acts = config.mode == Mode::Enforce;
    let run = Run {
        looks: dry_run || !acts,
        mode: config.mode,
        now,
    };
    let running = Running::now()?;
    let (mut lines, mut ok) = (Vec::new(), true);
    for source in &config.stores {
        let name = &source.name;
        let Some(template) = source.template() else {
            log(&format!(
                "{name}: no per-user path in {}; skipped",
                source.config
            ));
            continue;
        };
        if !shares::answers(&template.parent, shares::ANSWER)? {
            log(&format!(
                "{name}: {} is on a share that does not answer; skipped",
                template.parent.display()
            ));
            ok = false; // the other stores are still cleaned
            continue;
        }
        let is_there = shares::is_dir(&template.parent)?;
        if !run.looks {
            for trash in leftover_trash(&template.parent) {
                store::remove_trash(&trash)?;
            }
        }
        let known = if is_there {
            let table = ct_sys::mounts::Table::read();
            table.map_or_else(
                |error| Known {
                    known: false,
                    why: format!("the mount table cannot be read: {error}"),
                },
                |table| clock_known(&template.parent, Clock::Access, &table),
            )
        } else {
            Known {
                known: true,
                why: String::new(),
            }
        };
        if !known.known {
            log(&format!(
                "{name}: no store is removed as unused: {}",
                known.why
            ));
        }
        let out = collect(config, source, &template, run, &running, &known)?;
        ok &= !out.failed;
        let counted = if acts {
            "container_storage_gc_removed"
        } else {
            "container_storage_gc_due"
        };
        let own = ("store", name.as_str());
        for reason in Reason::ALL {
            let count = out.removed.get(&reason).copied().unwrap_or(0);
            let labels = [own, ("reason", reason.name())];
            lines.push(line(counted, &labels, &count.to_string()));
        }
        let spared = out.spared.to_string();
        lines.push(line("container_storage_gc_busy", &[own], &spared));
        let clock = u8::from(known.known).to_string();
        lines.push(line("container_storage_gc_clock_known", &[own], &clock));
        if is_there {
            let ratio = round_to(used_ratio(&template.parent, 0)?, 4);
            let ratio = float_repr(ratio);
            lines.push(line("container_storage_gc_used_ratio", &[own], &ratio));
        }
    }
    let enforced = u8::from(acts).to_string();
    lines.push(line::<&str, &str>(
        "container_storage_gc_enforced",
        &[],
        &enforced,
    ));
    Ok((lines, ok))
}

fn run(config: &Config, dry_run: bool) -> Result<u8, Failure> {
    let now = time::now();
    let kept = config.textfile_kept.as_deref().map(Path::new);
    let textfile = Some(Path::new(&config.textfile)).filter(|path| !path.as_os_str().is_empty());
    let old = match textfile {
        Some(path) => files::read_textfile(path, kept)?,
        None => String::new(),
    };
    let (mut lines, ok) = collected(config, dry_run, now)?;
    if let Some(path) = textfile.filter(|_| !dry_run) {
        if ok {
            lines.push(format!("{LAST_SUCCESS} {}", truncate(now)));
        } else {
            // The last success stays: the staleness alert then fires.
            let last = ct_text::text::lines(&old).into_iter();
            let last = last.filter(|line| line.starts_with("container_storage_gc_last_success"));
            lines.extend(last.map(str::to_owned));
        }
        lines.sort();
        files::write_textfile(path, &(lines.join("\n") + "\n"), kept)?;
    }
    Ok(if ok { OK } else { AT_RISK })
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let (path, dry_run) = match arguments {
        [path] => (path, false),
        [path, option] if option == "--dry-run" => (path, true),
        _ => {
            output::say("usage: container-storage-gc CONFIG.json [--dry-run]");
            return ExitCode::from(CANNOT_RUN);
        }
    };
    run_main(NAME, || run(&Config::load(path)?, dry_run))
}
