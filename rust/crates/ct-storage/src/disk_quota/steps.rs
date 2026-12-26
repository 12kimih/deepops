//! The steps that set a file system's quotas up, keep the limits come due and undo it all.

use super::commands::{Action, Step, argv, quotas_on, run};
use super::config::{Config, People};
use super::levels::{due as due_of, wanted};
use super::report::{Kind, exists, held, left_as_is, left_line, mounted};
use super::{projects, scale};
use crate::bot_serve::joined;
use crate::fault::Error;

/// The mount options of journaled quota files, which an ext4 without its quota feature keeps.
const JOURNALED: &[&str] = &["usrjquota=aquota.user", "jqfmt=vfsv1"];
const FEATURE: &[&str] = &["usrquota"];
/// The mount options that turn XFS user quotas on; the mount table says usrquota.
const XFS_USER_OPTIONS: &[&str] = &["usrquota", "uquota", "quota", "uqnoenforce"];
const QUOTA_FILE: &str = "aquota.user";

/// Why a file system mounted without some options has no quotas: /etc/fstab has one writer, and
/// it is not this program.
pub(super) fn refused_options(mount: &str, options: &str) -> Error {
    Error::Refused(format!(
        "{mount} is mounted without {options}: add it to its entry in host_baseline_mount_options and run playbooks/generic/host-baseline.yml (it sets /etc/fstab and remounts), then run this again"
    ))
}

/// Whether tune2fs reports ext4's quota feature.
fn has_feature(said: &str) -> bool {
    let line = ct_text::text::lines(said)
        .into_iter()
        .find_map(|line| line.strip_prefix("Filesystem features:"));
    line.is_some_and(|features| ct_text::text::words(features).contains(&"quota"))
}

/// The steps that turn a file system's user quotas on, in order.
pub(super) fn turn_on(mount: &str) -> Result<Vec<Step>, Error> {
    let found = mounted(mount)?;
    match found.kind {
        Some(Kind::Gpfs) => {
            scale::ready(mount, &found.device)?;
            return Ok(Vec::new());
        }
        Some(Kind::Xfs) => {
            // On from the mount itself: nothing to make or to turn on.
            return if found.has_any(XFS_USER_OPTIONS) {
                Ok(Vec::new())
            } else {
                Err(refused_options(mount, "usrquota"))
            };
        }
        Some(Kind::Ext4) => {}
        None => {
            return Err(Error::Refused(format!(
                "{mount} is {}; user quotas are set on ext4, xfs and gpfs",
                found.fstype
            )));
        }
    }
    let feature = has_feature(&run(&["tune2fs", "-l", &found.device])?);
    let options = if feature { FEATURE } else { JOURNALED };
    if !options.iter().all(|option| found.has(option)) {
        return Err(refused_options(mount, &options.join(",")));
    }
    if quotas_on("-pu", mount)? {
        return Ok(Vec::new());
    }
    let mut steps = Vec::new();
    // Journaled quota files miss whatever was written while quotas were off, so every turning
    // on counts afresh first; with the quota feature the kernel keeps the counts itself.
    if !feature {
        let check = argv(&["quotacheck", "-cum", mount]);
        steps.push(Step {
            text: check.join(" "),
            action: Action::Scan(check),
        });
    }
    steps.push(Step::run(argv(&["quotaon", "-u", mount])));
    Ok(steps)
}

/// The steps that set every user's hard limits due now. `fresh`: the quotas are turned on by an
/// earlier step, so nothing can be read yet and every limit is set.
fn limit_steps(mount: &str, config: &Config, now: f64, fresh: bool) -> Result<Vec<Step>, Error> {
    let found = mounted(mount)?;
    if found.kind == Some(Kind::Gpfs) {
        return scale::limit_steps(mount, &found.device, config, now);
    }
    let mut want = wanted(&due_of(config.people(mount), now), config, Some(now), 1)?;
    want.sort_unstable_keys();
    let have = if fresh {
        std::collections::BTreeMap::new()
    } else {
        held(mount, config)?
    };
    let differs = want.iter().filter(|(user, levels)| {
        let holds = |account: &super::report::Account| {
            account.row.holds(levels.block_hard, levels.file_hard)
        };
        !have.get(*user).is_some_and(holds)
    });
    let mut steps: Vec<Step> = differs
        .map(|(user, levels)| Step::set_quota(user, levels.block_hard, levels.file_hard, mount))
        .collect();
    let released = config
        .release
        .iter()
        .filter(|user| !want.contains_key(*user));
    steps.extend(lifted(released, &have, mount));
    Ok(steps)
}

/// The steps that lift what limits the users hold.
fn lifted<'u>(
    users: impl Iterator<Item = &'u String>,
    have: &std::collections::BTreeMap<String, super::report::Account>,
    mount: &str,
) -> Vec<Step> {
    users
        .filter(|user| have.get(*user).is_some_and(|account| account.row.limited()))
        .map(|user| Step::set_quota(user, 0, 0, mount))
        .collect()
}

pub(super) fn apply(config: &Config, now: f64) -> Result<Vec<Step>, Error> {
    let mut steps = Vec::new();
    for mount in config.filesystems.keys() {
        let on = turn_on(mount)?;
        let fresh = on.iter().any(|step| step.text.starts_with("quotaon "));
        steps.extend(on);
        steps.extend(limit_steps(mount, config, now, fresh)?);
    }
    steps.extend(projects::steps(config)?);
    Ok(steps)
}

/// The steps that set the limits come due on each file system whose quotas are on: never a
/// quotacheck or a quotaon, which are a deploy's. Where the quotas are not ready and limits are
/// due, a step fails with why: nobody is held to them.
pub(super) fn due(config: &Config, now: f64) -> Result<Vec<Step>, Error> {
    let mut steps = Vec::new();
    for (mount, people) in &config.filesystems {
        let why = match turn_on(mount) {
            Ok(on) if on.is_empty() => {
                steps.extend(limit_steps(mount, config, now, false)?);
                continue;
            }
            Ok(_) => "its quotas are off".to_owned(),
            Err(error @ Error::Refused(_)) => error.to_string(),
            Err(error) => return Err(error),
        };
        if !due_of(people, now).is_empty() {
            steps.push(Step {
                text: format!("set the limits due on {mount}"),
                action: Action::NotReady(why),
            });
        }
    }
    Ok(steps)
}

/// Everybody whose limit this program may have set on a file system.
fn managed<'c>(people: &'c People, config: &'c Config) -> impl Iterator<Item = &'c String> {
    let mut users: Vec<&String> = people.keys().chain(&config.release).collect();
    users.sort_unstable();
    users.dedup();
    users.into_iter()
}

/// The steps that take the user quotas of a file system away. Its mount options are not this
/// program's to drop: with them left, the next boot turns quotas on again.
fn remove_from(mount: &str, people: &People, config: &Config) -> Result<Vec<Step>, Error> {
    let found = mounted(mount)?;
    match found.kind {
        Some(Kind::Gpfs) => {
            let have = held(mount, config)?;
            let users = scale::explicit(&have, managed(people, config));
            return Ok(scale::default_steps(&found.device, users));
        }
        Some(Kind::Xfs) => {
            let have = held(mount, config)?;
            return Ok(lifted(managed(people, config), &have, mount));
        }
        _ => {}
    }
    let mut steps = Vec::new();
    if quotas_on("-pu", mount)? {
        let have = held(mount, config)?;
        steps.extend(lifted(managed(people, config), &have, mount));
        steps.push(Step::run(argv(&["quotaoff", "-u", mount])));
    }
    let file = joined(mount, QUOTA_FILE);
    if exists(&file) {
        steps.push(Step {
            text: format!("remove {file}"),
            action: Action::RemoveFile(file),
        });
    }
    Ok(steps)
}

pub(super) fn remove(config: &Config) -> Result<Vec<Step>, Error> {
    let mut steps = projects::remove_steps(config)?;
    for (mount, people) in &config.filesystems {
        steps.extend(remove_from(mount, people, config)?);
    }
    Ok(steps)
}

/// A line for each file system that names the accounts left as they are there. One whose quotas
/// are not on yet holds nobody's limit, and has nothing to read.
pub(super) fn left_lines(config: &Config) -> Result<Vec<String>, Error> {
    let mut lines = Vec::new();
    for mount in config.filesystems.keys() {
        if !turn_on(mount)?.is_empty() {
            continue;
        }
        let left = left_as_is(&held(mount, config)?, config, mount);
        if !left.is_empty() {
            lines.push(left_line(mount, &left));
        }
    }
    Ok(lines)
}
