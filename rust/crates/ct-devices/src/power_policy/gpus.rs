//! The GPUs, held at the node's policy, never a job's: persistence mode on, the node's power cap
//! or the default limit, the default application clocks, and no clock lock.
//!
//! The driver reports no locked clock while it does not limit, so a lock on an idle GPU is seen
//! once the GPU works.

use std::env;
use std::fs;
use std::path::Path;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, Done, outcome};
use ct_sys::{output, signals};
use ct_text::number::{general, parse_float, parse_int};
use ct_text::text::{all_digits, lines, strip};
use indexmap::IndexMap;
use nix::unistd::{AccessFlags, access};

use super::{Action, Gpu, NAME, Row, below, paths};

/// One nvidia-smi call: a hung driver must not hold the boot.
const TIMEOUT: Duration = Duration::from_mins(1);
/// nvidia-smi's status for "No devices were found": a driver without GPUs has no GPU settings,
/// which a failed one does not mean.
const NO_DEVICES: i32 = 6;
/// Its status for a setting the GPU does not support: nothing to put back there.
const NOT_SUPPORTED: i32 = 3;
/// nvidia-smi rounds a limit it was given.
const WATTS_SLACK: f64 = 0.5;
const FIELDS: [&str; 9] = [
    "index",
    "persistence_mode",
    "power.limit",
    "power.default_limit",
    "clocks.applications.graphics",
    "clocks.default_applications.graphics",
    "clocks.applications.memory",
    "clocks.default_applications.memory",
    "clocks_event_reasons.applications_clocks_setting",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Setting {
    /// nvidia-persistenced's: reported, not set.
    Persistence,
    PowerLimit,
    ApplicationClocks,
    ClockLock,
}

impl Setting {
    const ALL: [Setting; 4] = [
        Setting::Persistence,
        Setting::PowerLimit,
        Setting::ApplicationClocks,
        Setting::ClockLock,
    ];

    fn name(self) -> &'static str {
        match self {
            Setting::Persistence => "gpu/persistence",
            Setting::PowerLimit => "gpu/power_limit",
            Setting::ApplicationClocks => "gpu/application_clocks",
            Setting::ClockLock => "gpu/clock_lock",
        }
    }
}

/// What nvidia-smi says of a GPU, each figure as it words it ("[N/A]").
#[derive(Debug, Clone)]
struct Card {
    persistence: String,
    limit: String,
    default_limit: String,
    /// Of the graphics and of the memory: the application clock and its default.
    clocks: [(&'static str, String, String); 2],
    lock: String,
}

impl Card {
    /// The power limit it should hold: the node's cap, which is within the card's own range,
    /// else its default.
    fn target(&self, cap: Option<f64>) -> Option<f64> {
        cap.or_else(|| parse_float(&self.default_limit))
    }

    /// Each setting it is off, with what it holds and what is wanted.
    fn off(&self, cap: Option<f64>) -> Vec<(Setting, String, String)> {
        let mut found = Vec::new();
        if self.persistence != "Enabled" {
            let holds = self.persistence.clone();
            found.push((Setting::Persistence, holds, "Enabled".to_owned()));
        }
        let known = parse_float(&self.limit).zip(parse_float(&self.default_limit));
        if let Some(((limit, _), want)) = known.zip(self.target(cap))
            && (limit - want).abs() > WATTS_SLACK
        {
            let watts = |watts| format!("{} W", general(watts, 6));
            found.push((Setting::PowerLimit, watts(limit), watts(want)));
        }
        let clocks = self.clocks.iter().rev();
        let mut differ = clocks.filter(|(_, now, base)| {
            parse_float(now).is_some() && parse_float(base).is_some() && now != base
        });
        // Both are set back at once; the memory's is the one named.
        if let Some((kind, now, base)) = differ.next() {
            let holds = format!("{kind} {now} MHz");
            found.push((Setting::ApplicationClocks, holds, format!("{base} MHz")));
        }
        if self.lock == "Active" {
            let (holds, wants) = ("locked".to_owned(), "unlocked".to_owned());
            found.push((Setting::ClockLock, holds, wants));
        }
        found
    }

    /// The arguments of nvidia-smi that put a setting back.
    fn fixes(&self, setting: Setting, cap: Option<f64>) -> Vec<Vec<String>> {
        let words = |words: &[&str]| words.iter().map(|&word| word.to_owned()).collect();
        match setting {
            Setting::Persistence => Vec::new(),
            Setting::PowerLimit => {
                let watts = self.target(cap).map(|watts| general(watts, 6));
                vec![words(&["-pl", &watts.unwrap_or_default()])]
            }
            Setting::ApplicationClocks => vec![words(&["-rac"])],
            Setting::ClockLock => vec![words(&["-rgc"]), words(&["-rmc"])],
        }
    }
}

/// The program of a name as a shell finds it, or of a path as it is.
fn which(name: &str) -> Option<String> {
    let runs = |path: &str| {
        !Path::new(path).is_dir() && access(path, AccessFlags::F_OK | AccessFlags::X_OK).is_ok()
    };
    if name.contains('/') {
        return runs(name).then(|| name.to_owned());
    }
    let directories = env::var("PATH").unwrap_or_else(|_| "/bin:/usr/bin".to_owned());
    let mut each = directories.split(':').map(|directory| match directory {
        "" => name.to_owned(),
        directory => below(directory, name),
    });
    each.find(|path| runs(path))
}

/// The node's power cap in watts; None without one.
fn power_cap(path: &str) -> Option<f64> {
    // A file that is not there, or cannot be read, caps nothing.
    let bytes = fs::read(path).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    let value = text
        .lines()
        .find_map(|line| line.strip_prefix("NVIDIA_POWER_LIMIT_WATTS="))?;
    parse_float(strip(value)).filter(|&watts| watts != 0.0)
}

struct NvidiaSmi(String);

impl NvidiaSmi {
    fn run(&self, words: Vec<String>) -> Result<Done, Failure> {
        let argv = [self.0.clone()].into_iter().chain(words);
        let done = outcome(Call::new(argv, TIMEOUT));
        signals::check()?;
        Ok(done)
    }

    /// Every GPU it lists, by its index; an error in words when it fails.
    fn cards(&self) -> Result<Result<IndexMap<String, Card>, String>, Failure> {
        let done = self.run(vec![
            format!("--query-gpu={}", FIELDS.join(",")),
            "--format=csv,noheader,nounits".to_owned(),
        ])?;
        if done.status == NO_DEVICES {
            return Ok(Ok(IndexMap::new()));
        }
        if done.status != 0 {
            let why = if done.stderr.is_empty() {
                done.stdout
            } else {
                done.stderr
            };
            return Ok(Err(format!(
                "nvidia-smi --query-gpu failed ({}): {why}",
                done.status
            )));
        }
        let mut found = IndexMap::new();
        for line in lines(&done.stdout) {
            let cells: Vec<String> = line.split(',').map(|cell| strip(cell).to_owned()).collect();
            // A line of another shape is no GPU's.
            let Ok(cells) = <[String; 9]>::try_from(cells) else {
                continue;
            };
            let [
                index,
                persistence,
                limit,
                default_limit,
                graphics,
                default_graphics,
                memory,
                default_memory,
                lock,
            ] = cells;
            let card = Card {
                persistence,
                limit,
                default_limit,
                clocks: [
                    ("graphics", graphics, default_graphics),
                    ("memory", memory, default_memory),
                ],
                lock,
            };
            found.insert(index, card);
        }
        Ok(Ok(found))
    }
}

/// How many NVIDIA GPUs the PCI buses hold, with or without a driver.
fn on_the_bus(sys_root: &str) -> Result<usize, Failure> {
    let read = |device: &str, name: &str| fs::read_to_string(format!("{device}/{name}")).ok();
    let is_gpu = |device: &String| {
        let vendor = read(device, "vendor");
        let class = read(device, "class");
        // Of a display controller, vendor 0x10de.
        vendor.is_some_and(|vendor| strip(&vendor) == "0x10de")
            && class.is_some_and(|class| class.starts_with("0x0300") || class.starts_with("0x0302"))
    };
    let devices = paths(&below(sys_root, "bus/pci/devices/*"))?;
    Ok(devices.iter().filter(|device| is_gpu(device)).count())
}

/// The rows of the GPUs' settings; none where there is no nvidia-smi.
pub(super) fn rows(gpu: &Gpu, sys_root: &str, action: Action) -> Result<Vec<Row>, Failure> {
    let Some(smi) = which(&gpu.nvidia_smi).map(NvidiaSmi) else {
        return Ok(Vec::new());
    };
    let cap = power_cap(&gpu.power_cap_file);
    let mut rows = Setting::ALL.map(|setting| Row::new(setting.name()));
    let mut cards = match smi.cards()? {
        Ok(cards) => cards,
        Err(why) => {
            // One image for nodes with and without GPUs: where the bus has none, no driver loads
            // and nvidia-smi fails as it does for a broken one.
            if on_the_bus(sys_root)? > 0 {
                output::say(&format!("{NAME}: {why}"));
                for row in &mut rows {
                    row.refused = 1;
                }
            }
            return Ok(rows.into());
        }
    };
    let count = i64::try_from(cards.len()).unwrap_or(i64::MAX);
    for row in &mut rows {
        row.files = count;
    }
    cards
        .sort_by_cached_key(|index, _| parse_int(index).filter(|_| all_digits(index)).unwrap_or(0));
    for (index, card) in &cards {
        for (setting, have, want) in card.off(cap) {
            let row = rows.iter_mut().find(|row| row.setting == setting.name());
            let Some(row) = row else { continue };
            row.off += 1;
            let place = format!("GPU {index} {}", setting.name());
            if action == Action::Check {
                output::write(&format!("{place}: {have}, wants {want}\n"))?;
                continue;
            }
            let fixes = card.fixes(setting, cap);
            let mut failed = None;
            for fix in &fixes {
                let words = ["-i".to_owned(), index.clone()].into_iter();
                let words: Vec<String> = words.chain(fix.iter().cloned()).collect();
                let done = smi.run(words.clone())?;
                if done.status != 0 && done.status != NOT_SUPPORTED && failed.is_none() {
                    failed = Some(words.join(" "));
                }
            }
            let why = match failed {
                Some(words) => format!("nvidia-smi {words} failed"),
                None if fixes.is_empty() => "nvidia-persistenced keeps it".to_owned(),
                None => {
                    output::write(&format!("{place}: {have} -> {want}\n"))?;
                    continue;
                }
            };
            row.refuse(&format!("{place}: {have}, not {want} ({why})"));
        }
    }
    Ok(rows.into())
}
