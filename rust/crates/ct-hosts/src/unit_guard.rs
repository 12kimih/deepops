//! The units a host keeps up, read before and after a change that runs other people's scripts
//! (a package's removal, an upgrade, a reboot), so none is left down unseen.
//!
//! Watched is every unit of [`KINDS`] that runs now, not only those the boot target pulls in: a
//! service a socket or D-Bus started is stopped by a script as easily as one the boot started.
//! Left out are a transient unit, one in a user's slice, a mount systemd has no file for, and
//! the units of the change's own packages.
//!
//! After the change a unit still on the host that no longer runs is stopped, unless it starts
//! again when asked for (a running socket, path or automount triggers it, or D-Bus activates its
//! bus name). A unit whose file went with its package is the change's own. After a reboot only
//! the units the boot target pulls in are expected back, and of those not systemd's own one-shots
//! that run only where /usr was updated since the last boot, or at a machine's first: they ran at
//! one boot and rightly not at the next ([`not_due`]).

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::sync::LazyLock;

use ct_text::Json;
use ct_text::json::{self, Map, object};
use ct_text::text::{lines, words};
use indexmap::IndexMap;
use regex::Regex;

use crate::fixed;

const PROPERTIES: &str = "Id,Names,LoadState,ActiveState,UnitFileState,Job,InvocationID,TriggeredBy,\
    BusName,Slice,Transient,FragmentPath,SourcePath,PartOf,BindsTo,Requires,Type,ConditionResult";
const KINDS: [&str; 5] = ["service", "socket", "timer", "path", "mount"];
/// The kinds the boot target is held to where mounts are not looked at.
pub(crate) const BOOT_KINDS: [&str; 4] = ["service", "socket", "timer", "path"];
/// The system bus's service activation directories (dbus-daemon(1)): a file named after each
/// bus name D-Bus starts on demand.
const BUS_DIRS: [&str; 3] = [
    "/usr/local/share/dbus-1/system-services",
    "/usr/share/dbus-1/system-services",
    "/lib/dbus-1/system-services",
];
/// The conditions that hold at some boots only, on a host nothing is wrong with
/// (systemd.unit(5)): after /usr was updated, and at a machine's first boot.
const OCCASIONS: [&str; 2] = ["ConditionNeedsUpdate", "ConditionFirstBoot"];
/// And while the machine's id is a mount of its own, which it is at a boot that found none
/// (systemd-machine-id-commit.service(8)).
const MACHINE_ID: (&str, &str) = ("ConditionPathIsMountPoint", "/etc/machine-id");
static LISTED: LazyLock<Regex> = LazyLock::new(|| {
    fixed(r"([A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.(service|socket|timer|path|mount))\s*$")
});

/// The properties `systemctl show` gives of a unit.
#[derive(Debug, Clone, Default)]
pub(crate) struct Unit(BTreeMap<String, String>);

impl Unit {
    /// A property, "" where it is not shown.
    pub(crate) fn of(&self, property: &str) -> &str {
        self.find(property).unwrap_or_default()
    }

    pub(crate) fn find(&self, property: &str) -> Option<&str> {
        self.0.get(property).map(String::as_str)
    }

    fn is_loaded_and_active(&self) -> bool {
        self.of("LoadState") == "loaded" && self.of("ActiveState") == "active"
    }

    /// On its way up: activating or reloading, or not yet active with a job of systemd's queued
    /// for it (a boot that has not reached it, a restart).
    fn is_starting(&self) -> bool {
        let active = self.of("ActiveState");
        matches!(active, "activating" | "reloading")
            || (active != "active" && !matches!(self.of("Job"), "" | "0"))
    }

    fn is_moving(&self) -> bool {
        matches!(
            self.of("ActiveState"),
            "activating" | "deactivating" | "reloading"
        ) || self.is_starting()
    }

    fn is_of_a_session(&self) -> bool {
        let slice = self.of("Slice");
        slice == "user.slice" || slice.starts_with("user-")
    }

    /// A mount systemd has no file for: a program, a container or a person made it.
    fn is_unowned_mount(&self, name: &str) -> bool {
        kind(name) == "mount"
            && self.of("FragmentPath").is_empty()
            && matches!(self.of("SourcePath"), "" | "/proc/self/mountinfo")
    }
}

/// Units by name, in the order they were shown.
pub(crate) type Units = IndexMap<String, Unit>;

fn kind(name: &str) -> &str {
    name.rsplit('.').next().unwrap_or(name)
}

/// The units of some kinds in a `systemctl list-dependencies` listing (one unit a line,
/// indented; a state mark or a tree's branch may lead it), sorted.
pub(crate) fn wanted(dependencies: &str, kinds: &[&str]) -> Vec<String> {
    let found: BTreeSet<String> = lines(dependencies)
        .into_iter()
        .filter_map(|line| LISTED.captures(line))
        .filter(|found| {
            found
                .get(2)
                .is_some_and(|kind| kinds.contains(&kind.as_str()))
        })
        .filter_map(|found| found.get(1).map(|name| name.as_str().to_owned()))
        .collect();
    found.into_iter().collect()
}

/// The units of a `systemctl show` of several, blocks parted by an empty line.
pub(crate) fn parse(show: &str) -> Units {
    let mut units = Units::new();
    for block in show.split("\n\n") {
        let fields = lines(block)
            .into_iter()
            .filter_map(|line| line.split_once('='));
        let unit = Unit(
            fields
                .map(|(name, value)| (name.to_owned(), value.to_owned()))
                .collect(),
        );
        if !unit.of("Id").is_empty() {
            units.insert(unit.of("Id").to_owned(), unit);
        }
    }
    units
}

/// The bus names D-Bus starts on demand: each activation file is named after its bus name.
pub(crate) fn activatable() -> BTreeSet<String> {
    BUS_DIRS
        .iter()
        // A directory that is not there activates nothing.
        .filter_map(|directory| fs::read_dir(directory).ok())
        .flatten()
        .filter_map(Result::ok)
        .filter_map(|entry| {
            let name = entry.file_name().to_string_lossy().into_owned();
            name.strip_suffix(".service").map(str::to_owned)
        })
        .collect()
}

/// What a unit was before the change.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Before {
    enabled: String,
    invocation: String,
    /// Whether the boot target pulls it in.
    boot: bool,
}

/// The units that ran before the change, sorted by name.
pub(crate) type Snapshot = BTreeMap<String, Before>;

impl Before {
    pub(crate) fn json(&self) -> Json {
        object([
            ("enabled", self.enabled.as_str().into()),
            ("invocation", self.invocation.as_str().into()),
            ("boot", self.boot.into()),
        ])
    }

    /// A snapshot without the boot's mark held only the units the boot pulls in.
    fn read(value: &Json) -> Self {
        let text = |key| value.get(key).text().to_owned();
        Before {
            enabled: text("enabled"),
            invocation: text("invocation"),
            boot: value.find("boot").is_none_or(Json::truthy),
        }
    }
}

pub(crate) fn read_snapshot(units: &Map) -> Snapshot {
    let units = units.iter();
    units
        .map(|(name, was)| (name.to_owned(), Before::read(was)))
        .collect()
}

/// Asks systemctl; the error is the asker's own.
pub(crate) trait Systemctl {
    type Error;
    fn ask(&self, arguments: &[&str]) -> Result<String, Self::Error>;

    /// Runs a whole command line: its exit status, 127 where the program is not there, and its
    /// output.
    fn run(&self, argv: &[&str]) -> Result<(i32, String), Self::Error>;

    fn show(&self, names: &[&str]) -> Result<Units, Self::Error> {
        let property = format!("--property={PROPERTIES}");
        let mut arguments = vec!["show", &property, "--"];
        arguments.extend(names);
        Ok(parse(&self.ask(&arguments)?))
    }
}

/// What runs now and a change is held to.
pub(crate) fn snapshot<S: Systemctl>(systemctl: &S) -> Result<Snapshot, S::Error> {
    let tree = systemctl.ask(&["list-dependencies", "--plain", "--all", "default.target"])?;
    let boot: BTreeSet<String> = wanted(&tree, &KINDS).into_iter().collect();
    let kinds = format!("--type={}", KINDS.join(","));
    let running = systemctl.ask(&[
        "list-units",
        "--all",
        "--plain",
        "--no-legend",
        "--state=active",
        &kinds,
    ])?;
    let running = lines(&running)
        .into_iter()
        .filter_map(|line| words(line).first().copied());
    let names: BTreeSet<&str> = boot.iter().map(String::as_str).chain(running).collect();
    if names.is_empty() {
        return Ok(Snapshot::new());
    }
    let names: Vec<&str> = names.into_iter().collect();
    Ok(watched(&systemctl.show(&names)?, &boot))
}

fn watched(shown: &Units, boot: &BTreeSet<String>) -> Snapshot {
    let held = |(name, unit): &(&String, &Unit)| {
        unit.is_loaded_and_active()
            && KINDS.contains(&kind(name))
            && unit.of("Transient") != "yes"
            && !unit.is_of_a_session()
            && (!unit.is_unowned_mount(name) || boot.contains(*name))
    };
    let was = |(name, unit): (&String, &Unit)| {
        let before = Before {
            enabled: unit.of("UnitFileState").to_owned(),
            invocation: unit.of("InvocationID").to_owned(),
            boot: boot.contains(name),
        };
        (name.clone(), before)
    };
    shown.iter().filter(held).map(was).collect()
}

/// The units named and those that trigger them: whether these run tells a unit started on
/// demand. systemctl answers for a unit it does not know too.
pub(crate) fn read<S: Systemctl>(systemctl: &S, names: &[&str]) -> Result<Units, S::Error> {
    if names.is_empty() {
        return Ok(Units::new());
    }
    let mut shown = systemctl.show(names)?;
    let triggers: BTreeSet<String> = shown
        .values()
        .flat_map(|unit| words(unit.of("TriggeredBy")))
        .filter(|trigger| !shown.contains_key(*trigger))
        .map(str::to_owned)
        .collect();
    if !triggers.is_empty() {
        let triggers: Vec<&str> = triggers.iter().map(String::as_str).collect();
        shown.extend(systemctl.show(&triggers)?);
    }
    Ok(shown)
}

/// The units expected to run after a reboot: those the boot pulls in.
pub(crate) fn expected(before: &Snapshot) -> impl Iterator<Item = (&str, &Before)> {
    let booted = before.iter().filter(|(_, was)| was.boot);
    booted.map(|(name, was)| (name.as_str(), was))
}

/// How many of the expected units still change state.
pub(crate) fn moving(before: &Snapshot, shown: &Units) -> usize {
    expected(before)
        .filter(|(name, _)| shown.get(*name).is_some_and(Unit::is_moving))
        .count()
}

fn is_on_demand(unit: &Unit, shown: &Units, buses: &BTreeSet<String>) -> bool {
    let runs = |name: &str| {
        shown
            .get(name)
            .is_some_and(|unit| unit.of("ActiveState") == "active")
    };
    words(unit.of("TriggeredBy")).into_iter().any(runs)
        || (!unit.of("BusName").is_empty() && buses.contains(unit.of("BusName")))
}

/// The D-Bus path of a unit: each byte but a letter or a digit, and a leading digit, as `_` and
/// its two hexadecimal digits (`sd_bus_path_encode(3)`).
fn object_path(name: &str) -> String {
    let escaped = name.bytes().enumerate().map(|(at, byte)| {
        if byte.is_ascii_alphabetic() || (at > 0 && byte.is_ascii_digit()) {
            char::from(byte).to_string()
        } else {
            format!("_{byte:02x}")
        }
    });
    format!(
        "/org/freedesktop/systemd1/unit/{}",
        escaped.collect::<String>()
    )
}

/// A condition of a unit, as the system manager has it.
struct Condition {
    kind: String,
    /// Marked `|`: any one of those marked so is enough.
    is_one_of_several: bool,
    is_negated: bool,
    argument: String,
    /// 1 held, -1 failed, 0 not known.
    result: i64,
}

impl Condition {
    fn read(given: &Json) -> Option<Self> {
        let [kind, one_of_several, negated, argument, result] = given.items() else {
            return None;
        };
        Some(Condition {
            kind: kind.text().to_owned(),
            is_one_of_several: one_of_several.truthy(),
            is_negated: negated.truthy(),
            argument: argument.text().to_owned(),
            result: result.as_int().unwrap_or_default(),
        })
    }

    /// One that holds at some boots only.
    fn is_occasion(&self) -> bool {
        let of_a_kind = OCCASIONS.contains(&self.kind.as_str())
            || (self.kind.as_str(), self.argument.as_str()) == MACHINE_ID;
        !self.is_negated && of_a_kind
    }

    /// The manager forgets each condition's result when it is reloaded, and keeps the unit's
    /// alone: what it no longer knows is asked anew of systemd-analyze, which holds one
    /// condition to the host. One nobody can ask did not fail.
    fn has_failed<S: Systemctl>(&self, systemctl: &S) -> Result<bool, S::Error> {
        if self.result != 0 {
            return Ok(self.result < 0);
        }
        let not = if self.is_negated { "!" } else { "" };
        // A specifier's mark, in a unit's own language.
        let argument = self.argument.replace('%', "%%");
        let condition = format!("{}={not}{argument}", self.kind);
        let (status, _) = systemctl.run(&["systemd-analyze", "condition", &condition])?;
        Ok(status == 1)
    }
}

/// The conditions of a unit, none where the manager does not say.
fn conditions<S: Systemctl>(systemctl: &S, name: &str) -> Result<Vec<Condition>, S::Error> {
    let (status, answer) = systemctl.run(&[
        "busctl",
        "--json=short",
        "get-property",
        "org.freedesktop.systemd1",
        &object_path(name),
        "org.freedesktop.systemd1.Unit",
        "Conditions",
    ])?;
    let answer = json::parse(&answer).ok().filter(|_| status == 0);
    let given = answer.as_ref().map(|answer| answer.get("data").items());
    Ok(given
        .unwrap_or_default()
        .iter()
        .filter_map(Condition::read)
        .collect())
}

/// Whether a unit did not run since the boot was no occasion for it: of the conditions each must
/// hold, and of those marked `|` any one is enough.
fn had_no_occasion<S: Systemctl>(systemctl: &S, name: &str) -> Result<bool, S::Error> {
    let given = conditions(systemctl, name)?;
    let (enough, each): (Vec<_>, Vec<_>) = given
        .iter()
        .partition(|condition| condition.is_one_of_several);
    for condition in each {
        if condition.is_occasion() && condition.has_failed(systemctl)? {
            return Ok(true);
        }
    }
    if !enough.iter().any(|condition| condition.is_occasion()) {
        return Ok(false);
    }
    for condition in enough {
        if !condition.has_failed(systemctl)? {
            return Ok(false);
        }
    }
    Ok(true)
}

/// The expected units that did not run at this boot since it was no occasion for them: a one-shot
/// nobody enabled, whose conditions systemd found not to hold, and that for one that holds at some
/// boots only. Every other keeps to what it was: a unit whose device or file is gone since the
/// upgrade fails its condition too, and that is the fault.
pub(crate) fn not_due<S: Systemctl>(
    systemctl: &S,
    before: &Snapshot,
    shown: &Units,
) -> Result<BTreeSet<String>, S::Error> {
    let mut found = BTreeSet::new();
    for (name, _) in expected(before) {
        let is_asked = shown.get(name).is_some_and(|unit| {
            unit.of("LoadState") == "loaded"
                && unit.of("ActiveState") == "inactive"
                && unit.of("Type") == "oneshot"
                && unit.of("ConditionResult") == "no"
                && !is_enabled(unit.of("UnitFileState"))
        });
        if is_asked && had_no_occasion(systemctl, name)? {
            found.insert(name.to_owned());
        }
    }
    Ok(found)
}

fn is_enabled(state: &str) -> bool {
    matches!(state, "enabled" | "enabled-runtime")
}

/// What a reboot left down.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub(crate) struct Judged {
    /// Each unit that does not run, and its state now.
    pub(crate) stopped: Vec<(String, String)>,
    pub(crate) disabled: Vec<String>,
}

/// The expected units that neither run, nor are about to, nor start again on demand, and those
/// that are enabled no more; `undue` is what [`not_due`] found. A failed unit is stopped whatever
/// triggers it.
pub(crate) fn judge(
    before: &Snapshot,
    shown: &Units,
    buses: &BTreeSet<String>,
    undue: &BTreeSet<String>,
) -> Judged {
    let mut out = Judged::default();
    for (name, was) in expected(before) {
        let unit = shown.get(name).cloned().unwrap_or_default();
        let load = unit.find("LoadState").unwrap_or("not-found");
        let active = unit.find("ActiveState").unwrap_or("inactive");
        if load == "not-found" {
            continue;
        }
        if active != "active" && !unit.is_starting() && !undue.contains(name) {
            let masked = load == "masked";
            if masked || active == "failed" || !is_on_demand(&unit, shown, buses) {
                let state = if masked { "masked" } else { active };
                out.stopped.push((name.to_owned(), state.to_owned()));
            }
        }
        if is_enabled(&was.enabled) && unit.of("UnitFileState") == "disabled" {
            out.disabled.push(name.to_owned());
        }
    }
    out
}
