//! `host-drift`: what was changed on this host by hand, as `node_exporter` metrics.
//!
//! A hand change (a file under /etc, an edited conffile, a unit, a package a person installed, a
//! PAM stack edited around its tool) shows nowhere until someone looks, and the next deploy or
//! package run may undo or redo it. This audits the host on a timer and exports what it finds.
//!
//! The slow kind (the changed conffiles: every packaged file is read) is read every
//! `full_hours`; between, each file of the kept list is read again by itself. What owns or
//! claims an item is applied at every run, so a deploy that records a file clears it at the
//! next. Each item keeps the time it was first seen: one there at the first run that kept times
//! is the standing list, never new; one that appears later is new for `new_hours`.

mod config;
mod state;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_prom::textfile::{self, Series};
use ct_sys::exits::{Failure, OK};
use ct_sys::{files, output, time};
use ct_text::number::{float, truncate};
use ct_text::text::glob_matches;

use crate::audit::files::{
    Scripts, orphan_modules, unclaimed_software, unit_overrides, unowned_config,
};
use crate::audit::packages::{Owned, canonical, removed};
use crate::audit::{
    Claims, DEEPOPS, conffiles, copies, history, labelled, mount_table, pam, shown, sources,
};
use crate::forbidden::Values;
use config::{Allowance, Config};
use state::{State, Times};

const NAME: &str = "host-drift";
const PATH: &str = "/etc/cluster-tools/host-drift.json";
const HOUR: i64 = 3600;

/// What an item is.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Kind {
    UnownedConfig,
    UnitOverrides,
    PromptCopies,
    ChangedConffiles,
    HandApt,
    HandDnf,
    Pam,
    AptInsecure,
    DnfInsecure,
    UnclaimedSoftware,
    RemovedPackages,
    OrphanModules,
    DeepopsUnrecorded,
}

impl Kind {
    /// The changes of a person first, then the leftovers and a role's own gaps.
    const ALL: [Kind; 13] = [
        Kind::UnownedConfig,
        Kind::UnitOverrides,
        Kind::PromptCopies,
        Kind::ChangedConffiles,
        Kind::HandApt,
        Kind::HandDnf,
        Kind::Pam,
        Kind::AptInsecure,
        Kind::DnfInsecure,
        Kind::UnclaimedSoftware,
        Kind::RemovedPackages,
        Kind::OrphanModules,
        Kind::DeepopsUnrecorded,
    ];

    fn name(self) -> &'static str {
        match self {
            Kind::UnownedConfig => "unowned_config",
            Kind::UnitOverrides => "unit_overrides",
            Kind::PromptCopies => "prompt_copies",
            Kind::ChangedConffiles => "changed_conffiles",
            Kind::HandApt => "hand_apt",
            Kind::HandDnf => "hand_dnf",
            Kind::Pam => "pam",
            Kind::AptInsecure => "apt_insecure",
            Kind::DnfInsecure => "dnf_insecure",
            Kind::UnclaimedSoftware => "unclaimed_software",
            Kind::RemovedPackages => "removed_packages",
            Kind::OrphanModules => "orphan_modules",
            Kind::DeepopsUnrecorded => "deepops_unrecorded",
        }
    }

    fn named(name: &str) -> Option<Self> {
        Kind::ALL.into_iter().find(|kind| kind.name() == name)
    }

    fn class(self) -> &'static str {
        match self {
            Kind::RemovedPackages | Kind::OrphanModules | Kind::DeepopsUnrecorded => "info",
            _ => "hand",
        }
    }
}

/// The items of each kind, in their order.
type Items = BTreeMap<Kind, Vec<String>>;

/// What a run found.
struct Collected {
    found: Items,
    /// When the slow kind was last read whole, in seconds since 1970.
    full: i64,
    /// The slow kind before what owns or claims a file is taken out.
    slow: Vec<PathBuf>,
    /// What the component record claims.
    claims: Vec<String>,
}

fn day(seconds: f64) -> String {
    time::day(time::local(truncate(seconds.floor())))
}

fn collect(config: &Config, now: f64, before: &State) -> Result<Collected, Failure> {
    let claims = Claims::read(Path::new(&config.records));
    let mut owned = Owned::by_packages()?.with_staged(&config.manifests)?;
    owned.extend(&claims.files);
    let due = now - before.full.unwrap_or(0.0) >= float(config.full_hours) * float(HOUR);
    let kept = before.slow.as_ref().filter(|_| !due);
    let slow = match kept {
        Some(kept) => conffiles::still_changed(kept)?,
        None => conffiles::changed()?,
    };
    let data: Vec<PathBuf> = config
        .data
        .iter()
        .map(|path| canonical(Path::new(path)))
        .collect();
    let scripts = Scripts::default();
    let changed = slow.iter().filter(|path| {
        let path = canonical(path);
        !claims.files.contains(&path) && !data.contains(&path)
    });
    let table = mount_table()?;
    let mut found = Items::from([
        (
            Kind::UnownedConfig,
            unowned_config(&config.directories, &owned, &claims, &table),
        ),
        (
            Kind::UnitOverrides,
            unit_overrides(&owned, &scripts, &table),
        ),
        (
            Kind::PromptCopies,
            copies::found("/etc", &scripts, &table)
                .iter()
                .map(|copy| shown(&copy.path))
                .collect(),
        ),
        (
            Kind::ChangedConffiles,
            changed.map(|path| labelled(path)).collect(),
        ),
        (Kind::RemovedPackages, removed()?),
        (Kind::OrphanModules, orphan_modules(&owned)),
    ]);
    let since = day(now - float(config.history_days) * 86400.0);
    let logs = config.apt_logs()?;
    found.insert(
        Kind::HandApt,
        history::hand_apt(&logs, &since, &config.apt_tools),
    );
    let dnf = history::hand_dnf(&config.dnf_history, &since, &config.dnf_tools);
    found.insert(Kind::HandDnf, dnf);
    let mut stacks = pam::drift();
    stacks.extend(pam::authselect_drift());
    found.insert(Kind::Pam, stacks);
    found.insert(Kind::AptInsecure, sources::apt_insecure()?);
    found.insert(Kind::DnfInsecure, sources::dnf_insecure());
    if !config.software.is_empty() {
        let top = Path::new(&config.software);
        let software = unclaimed_software(top, &claims, &config.software_claims);
        found.insert(Kind::UnclaimedSoftware, software);
    }
    // A file a deepops role wrote that no record claims.
    let mut ours = Vec::new();
    for kind in [
        Kind::UnownedConfig,
        Kind::UnitOverrides,
        Kind::ChangedConffiles,
    ] {
        let items = found.remove(&kind).unwrap_or_default();
        let (own, rest): (Vec<_>, Vec<_>) =
            items.into_iter().partition(|item| item.ends_with(DEEPOPS));
        ours.extend(
            own.iter()
                .filter_map(|item| item.strip_suffix(DEEPOPS))
                .map(str::to_owned),
        );
        found.insert(kind, rest);
    }
    ours.sort();
    found.insert(Kind::DeepopsUnrecorded, ours);
    let mut claimed: Vec<String> = claims.files.iter().map(|path| shown(path)).collect();
    claimed.sort();
    let mut directories = claims.directories;
    directories.sort();
    claimed.extend(directories);
    Ok(Collected {
        found,
        full: truncate(if kept.is_some() {
            before.full.unwrap_or(now)
        } else {
            now
        }),
        slow,
        claims: claimed,
    })
}

/// When each item was first seen: as the last run had it, now for one new since; 0 (never new)
/// where the last run kept no times or did not look for the kind, and for an item a component
/// record claimed then (the claim went, nobody changed the file).
fn first_seen(found: &Items, before: &State, now: i64) -> BTreeMap<Kind, Times> {
    let claimed = |item: &str| {
        let own = canonical(Path::new(item));
        item.starts_with('/')
            && before.claims.iter().any(|claim| {
                if claim.ends_with('/') {
                    item.starts_with(claim.as_str())
                } else {
                    own == Path::new(claim)
                }
            })
    };
    found
        .iter()
        .map(|(kind, items)| {
            let known = before
                .first
                .as_ref()
                .and_then(|first| first.get(kind.name()));
            let seen = |item: &String| match known {
                None => 0,
                Some(known) => known
                    .get(item)
                    .copied()
                    .unwrap_or_else(|| if claimed(item) { 0 } else { now }),
            };
            (
                *kind,
                items
                    .iter()
                    .map(|item| (item.clone(), seen(item)))
                    .collect(),
            )
        })
        .collect()
}

/// The items split by what the site allows.
#[derive(Default)]
struct Sifted<'a> {
    left: Items,
    accepted: Items,
    /// The allowances that matched nothing, and those past their last day.
    unused: Vec<&'a Allowance>,
    expired: Vec<&'a Allowance>,
}

fn sift<'a>(found: &Items, allowed: &'a [Allowance], today: &str) -> Sifted<'a> {
    let is_past = |own: &&Allowance| {
        own.until
            .as_ref()
            .is_some_and(|until| until.as_str() < today)
    };
    let (expired, current): (Vec<_>, Vec<_>) = allowed.iter().partition(is_past);
    let mut used = vec![false; current.len()];
    let mut out = Sifted::default();
    for (kind, items) in found {
        for item in items {
            let mut hit = false;
            for (own, used) in current.iter().zip(&mut used) {
                if own.kind.is_none_or(|own| own == *kind) && glob_matches(item, &own.pattern) {
                    *used = true;
                    hit = true;
                }
            }
            let into = if hit {
                &mut out.accepted
            } else {
                &mut out.left
            };
            into.entry(*kind).or_default().push(item.clone());
        }
    }
    out.unused = current
        .into_iter()
        .zip(used)
        .filter(|(_, used)| !used)
        .map(|(own, _)| own)
        .collect();
    out.expired = expired;
    out
}

/// The items left that were first seen in the last hours, and when.
fn new_items(
    left: &Items,
    first: &BTreeMap<Kind, Times>,
    now: f64,
    hours: i64,
) -> BTreeMap<Kind, Times> {
    let recent = |when: &i64| *when != 0 && now - float(*when) < float(hours) * float(HOUR);
    let of = |(kind, items): (&Kind, &Vec<String>)| {
        let times = first.get(kind);
        let new = items.iter().filter_map(|item| {
            let when = times.and_then(|times| times.get(item)).copied()?;
            recent(&when).then(|| (item.clone(), when))
        });
        (*kind, new.collect())
    };
    left.iter().map(of).collect()
}

/// The counts of every kind looked for, and at most so many items of each, the new ones first.
fn metrics(
    found: &Items,
    sifted: &Sifted<'_>,
    new: &BTreeMap<Kind, Times>,
    full: i64,
    now: f64,
    limit: usize,
) -> Values {
    let mut values = Values::new();
    let mut put = |name: &str, labels: &[(&str, &str)], value: String| {
        values.insert(Series::new(name, labels), value);
    };
    for kind in Kind::ALL
        .into_iter()
        .filter(|kind| found.contains_key(kind))
    {
        let items = sifted
            .left
            .get(&kind)
            .map(Vec::as_slice)
            .unwrap_or_default();
        let none = Times::new();
        let fresh = new.get(&kind).unwrap_or(&none);
        let accepted = sifted.accepted.get(&kind).map_or(0, Vec::len);
        let own = ("kind", kind.name());
        let of_class = [own, ("class", kind.class())];
        put("host_drift_items", &of_class, items.len().to_string());
        put("host_drift_new_items", &of_class, fresh.len().to_string());
        put("host_drift_allowed_items", &[own], accepted.to_string());
        let (first, rest): (Vec<_>, Vec<_>) =
            items.iter().partition(|item| fresh.contains_key(*item));
        for item in first.into_iter().chain(rest).take(limit) {
            let labels = [own, ("item", item.as_str())];
            put("host_drift_item_info", &labels, "1".to_owned());
            if let Some(when) = fresh.get(item) {
                put(
                    "host_drift_new_item_timestamp_seconds",
                    &labels,
                    when.to_string(),
                );
            }
        }
    }
    put(
        "host_drift_allowances_unused",
        &[],
        sifted.unused.len().to_string(),
    );
    put(
        "host_drift_allowances_expired",
        &[],
        sifted.expired.len().to_string(),
    );
    put(
        "host_drift_last_full_timestamp_seconds",
        &[],
        full.to_string(),
    );
    let at = truncate(now).to_string();
    put("host_drift_last_success_timestamp_seconds", &[], at);
    values
}

fn run(config: &Config) -> Result<(), Failure> {
    let now = time::now();
    let before = State::load(&config.state)?;
    let collected = collect(config, now, &before)?;
    let sifted = sift(&collected.found, &config.allowed, &day(now));
    let first = first_seen(&collected.found, &before, truncate(now));
    let new = new_items(&sifted.left, &first, now, config.new_hours);
    state::save(&config.state, truncate(now), &collected, &first, &sifted)?;
    let values = metrics(
        &collected.found,
        &sifted,
        &new,
        collected.full,
        now,
        config.info_limit,
    );
    files::write_atomic(
        Path::new(&config.textfile),
        &textfile::render(&values),
        0o644,
    )
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let parser = Parser::new(
        NAME,
        "What was changed on this host by hand.",
        vec![
            Arg::word_or("action", "run").choices(&["run", "show"]),
            Arg::option(&["--config"]).default(PATH),
        ],
    );
    run_main(NAME, || {
        let given = parser.parse(arguments)?;
        let config = Config::load(given.text("config").unwrap_or(PATH))?;
        if given.text("action") == Some("show") {
            output::write(&state::show(&config.state)?)?;
        } else {
            run(&config)?;
        }
        Ok(OK)
    })
}
