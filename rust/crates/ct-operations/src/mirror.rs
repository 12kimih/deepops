//! Dated snapshots of upstream package repositories on shared storage. Under the root:
//!
//! - `.sync/<name>/`: each repository kept in step with its upstream (dnf reposync);
//! - `snapshots/<YYYY-MM-DD>/<name>/`: a snapshot, the packages linked from `.sync` (they take
//!   no second space), the metadata copied;
//! - `latest`: a link to the newest whole snapshot.
//!
//! A host reads one snapshot (its date, or latest), so every host and image installs the same
//! versions whenever it installs, and a version moves only with a new snapshot. One is published
//! only when every repository was fetched and its packages' signatures checked against its own
//! key: a repository that failed leaves latest where it was, and the run fails naming it. A day's second run
//! replaces that day's snapshot. Snapshots past those kept go, the oldest first, never a pinned
//! one or the one latest names.

mod config;
mod fetch;
mod snapshots;

use std::collections::BTreeMap;
use std::process::ExitCode;
use std::time::{Duration, UNIX_EPOCH};

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_prom::textfile::{Series, render};
use ct_sys::exits::{Failure, OK};
use ct_sys::files::{self, Hold};
use ct_sys::{output, shares, time};
use ct_text::number::{float_repr, round_to};

use crate::ended::UNPLANNED;
use crate::folders;
use config::Config;
use snapshots::Snapshots;

const NAME: &str = "package-mirror";
const DESCRIPTION: &str =
    "package_mirror: dated snapshots of upstream package repositories on shared storage.";
const CONFIG: &str = "/etc/cluster-tools/package-mirror.json";

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let parser = Parser::new(
        NAME,
        DESCRIPTION,
        vec![
            Arg::word("action").choices(&["sync", "show"]),
            Arg::option(&["--config"]).default(CONFIG),
        ],
    );
    let given = match parser.parse(&arguments) {
        Ok(given) => given,
        Err(failure) => return ExitCode::from(failure.status().0),
    };
    run_main(NAME, || {
        let config = Config::load(given.text("config").unwrap_or(CONFIG))?;
        shares::require([&config.root])?;
        if given.text("action") == Some("sync") {
            sync(&config)
        } else {
            show(&config)
        }
    })
}

/// The snapshots kept, and the one latest names.
fn show(config: &Config) -> Result<u8, Failure> {
    let snapshots = Snapshots::of(&config.root);
    let latest = snapshots.latest();
    for day in snapshots.days()? {
        let marks = [
            ("latest", latest.as_ref() == Some(&day)),
            ("pinned", config.pinned.contains(&day)),
        ];
        let marks: Vec<&str> = marks
            .into_iter()
            .filter_map(|(mark, on)| on.then_some(mark))
            .collect();
        let marks = if marks.is_empty() {
            String::new()
        } else {
            format!("  ({})", marks.join(", "))
        };
        output::write(&format!("{day}{marks}\n"))?;
    }
    Ok(OK)
}

/// Fetches every repository, publishes today's snapshot when all were fetched, prunes and writes
/// the metrics; 1 when a repository failed.
fn sync(config: &Config) -> Result<u8, Failure> {
    let root = config.root.as_path();
    if let Some(above) = root.parent()
        && !shares::is_dir(above)?
    {
        return Err(Failure::CannotRun(format!(
            "{}: its parent directory is missing (is the shared storage mounted?)",
            config.written_root
        )));
    }
    folders::make(root, 0o755)?;
    let fetched = root.join(".sync");
    let mut values = BTreeMap::new();
    let mut failed = false;
    let snapshots = Snapshots::of(root);
    let turn = match files::hold(&fetched, "package-mirror sync", Duration::ZERO)? {
        Hold::Ours(turn) => turn,
        Hold::Theirs(holder) => {
            return Err(Failure::CannotRun(format!("another sync runs ({holder})")));
        }
    };
    snapshots.recover()?;
    for repository in &config.repositories {
        let into = fetched.join(&repository.name);
        let began = time::now();
        let synced = fetch::fetch(repository, &into, config)?;
        if let Err(why) = &synced {
            output::say(&format!("{NAME}: {}: {why}", repository.name));
            failed = true;
        }
        let took = float_repr(round_to(time::now() - began, 1));
        let packages = fetch::count_packages(&into)?.to_string();
        let mut put = |name, value| {
            values.insert(Series::new(name, &[("repo", &repository.name)]), value);
        };
        put(
            "package_mirror_repo_synced",
            i32::from(synced.is_ok()).to_string(),
        );
        put("package_mirror_repo_sync_seconds", took);
        put("package_mirror_repo_packages", packages);
    }
    if !failed && !config.repositories.is_empty() {
        let names = config.repositories.iter().map(|own| own.name.as_str());
        snapshots.publish(
            names,
            &fetched,
            &time::day(time::local(time::seconds_now())),
        )?;
    }
    for day in snapshots.prune(config.keep, &config.pinned)? {
        output::write(&format!("{NAME}: removed the snapshot of {day}\n"))?;
    }
    drop(turn);
    values.insert(
        Series::new("package_mirror_snapshots", &[]),
        snapshots.days()?.len().to_string(),
    );
    if let Some(newest) = snapshots.latest() {
        let path = snapshots.path(&newest);
        let made = std::fs::metadata(&path)
            .and_then(|entry| entry.modified())
            .map_err(|error| Failure::file(&path, error))?;
        let made = made.duration_since(UNIX_EPOCH).unwrap_or_default();
        values.insert(
            Series::new("package_mirror_last_success_timestamp_seconds", &[]),
            made.as_secs().to_string(),
        );
    }
    files::write_textfile(&config.textfile, &render(&values), config.kept.as_deref())?;
    Ok(if failed { UNPLANNED } else { OK })
}
