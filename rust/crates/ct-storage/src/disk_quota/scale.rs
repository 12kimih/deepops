//! IBM Storage Scale: its file system's own quotas, read and set with its commands. They are
//! never turned on here: that is the storage cluster's administrators' to do.

use std::collections::BTreeMap;

use ct_sys::accounts;
use ct_text::number;
use indexmap::IndexMap;

use super::commands::{Action, Step, argv, run};
use super::config::Config;
use super::levels::{due, wanted};
use super::report::{Account, Row, held};
use crate::fault::Error;
use crate::storage_scale::{filesystem_attributes, user_quotas};

/// Where IBM's administration commands are; they are on nobody's PATH.
const BIN: &str = "/usr/lpp/mmfs/bin";
/// The most users one command names.
const USERS_PER_COMMAND: usize = 50;

fn command(name: &str) -> String {
    format!("{BIN}/{name}")
}

/// The block size in KiB of the file system of a device, or why its user quotas cannot be set
/// here: not enforced, per fileset, or the mount point is not its own.
pub(super) fn ready(mount: &str, device: &str) -> Result<i64, Error> {
    let text = run(&[
        &command("mmlsfs"),
        device,
        "-Q",
        "--perfileset-quota",
        "-B",
        "-T",
        "-Y",
    ])?;
    let attributes = filesystem_attributes(&text)
        .map_err(|error| Error::Refused(format!("mmlsfs {device}: {error}")))?;
    let attribute = |name: &str| attributes.get(name).map(String::as_str);
    let enforced = attribute("quotasEnforced").unwrap_or_default();
    if !enforced.split(';').any(|kind| kind == "user") {
        let enforced = if enforced.is_empty() {
            "none"
        } else {
            enforced
        };
        return Err(Error::Refused(format!(
            "{mount} ({device}): user quotas are not enforced (mmlsfs -Q: {enforced}); the storage cluster's administrators turn them on (mmchfs {device} -Q yes), never this tool"
        )));
    }
    if attribute("perfilesetQuotas").is_some_and(|quotas| quotas != "no") {
        return Err(Error::Refused(format!(
            "{mount} ({device}): user quotas are per fileset (--perfileset-quota); this tool sets a user's limit for the whole file system only"
        )));
    }
    if let Some(own) = attribute("defaultMountPoint").filter(|own| !own.is_empty() && *own != mount)
    {
        return Err(Error::Refused(format!(
            "{mount} is not {device}'s mount point {own}: a user's quota there is the whole file system's; list {own} instead"
        )));
    }
    let bytes = match attribute("blockSize").unwrap_or_default() {
        "" => 1024,
        text => number::parse_int(text).ok_or_else(|| {
            Error::Broken(format!(
                "invalid literal for int() with base 10: {}",
                ct_text::text::repr(text)
            ))
        })?,
    };
    Ok(bytes.div_euclid(1024).max(1))
}

/// Each user's quota by number. A usage below 0, the figures of several nodes not joined yet,
/// is 0.
pub(super) fn rows(device: &str) -> Result<IndexMap<String, Account>, Error> {
    let text = run(&[&command("mmrepquota"), "-u", "-n", "-Y", device])?;
    let quotas = user_quotas(&text)
        .map_err(|error| Error::Refused(format!("mmrepquota {device}: {error}")))?;
    let account = |(uid, quota): (String, crate::storage_scale::UserQuota)| {
        let row = Row {
            blocks: quota.block_usage.max(0),
            block_soft: quota.block_quota,
            block_hard: quota.block_limit,
            files: quota.files_usage.max(0),
            file_soft: quota.files_quota,
            file_hard: quota.files_limit,
        };
        let own = quota.remarks == "e";
        (uid, Account { row, own })
    };
    Ok(quotas.into_iter().map(account).collect())
}

/// Gives users back the file system's default quota.
pub(super) fn default_steps(device: &str, mut users: Vec<&String>) -> Vec<Step> {
    users.sort_unstable();
    let step = |chunk: &[&String]| {
        let mut words = argv(&[&command("mmedquota"), "-d", "-u"]);
        words.extend(chunk.iter().map(|&user| user.clone()));
        words.push(device.to_owned());
        Step::run(words)
    };
    users.chunks(USERS_PER_COMMAND).map(step).collect()
}

/// The users with a limit set for them, of those given.
pub(super) fn explicit<'u>(
    accounts: &BTreeMap<String, Account>,
    users: impl Iterator<Item = &'u String>,
) -> Vec<&'u String> {
    let set = |user: &&String| {
        accounts
            .get(*user)
            .is_some_and(|account| account.own && account.row.limited())
    };
    users.filter(set).collect()
}

/// The steps that set every user's hard limits due now, users of one limit in one command, and
/// give a released user the default back.
pub(super) fn limit_steps(
    mount: &str,
    device: &str,
    config: &Config,
    now: f64,
) -> Result<Vec<Step>, Error> {
    let block_kib = ready(mount, device)?;
    let mut want = wanted(
        &due(config.people(mount), now),
        config,
        Some(now),
        block_kib,
    )?;
    let have = held(mount, config)?;
    // mmsetquota refuses the whole list for one name the file system cannot resolve yet, an
    // account made moments ago. That person waits, and holds back nobody else's limits.
    let all = want.len();
    want.retain(|user, _| accounts::by_name(user).is_some());
    let mut steps = Vec::new();
    if want.len() < all {
        steps.push(Step {
            text: format!(
                "{mount}: {} without an account here yet, set on a later run",
                all - want.len()
            ),
            action: Action::Nothing,
        });
    }
    let mut by_limits: BTreeMap<(i64, i64), Vec<&str>> = BTreeMap::new();
    for (user, levels) in &want {
        let (block, files) = (levels.block_hard, levels.file_hard);
        if !have
            .get(user)
            .is_some_and(|account| account.row.holds(block, files))
        {
            by_limits.entry((block, files)).or_default().push(user);
        }
    }
    for ((block, files), mut users) in by_limits {
        users.sort_unstable();
        let block = if block == 0 {
            "0:0".to_owned()
        } else {
            format!("0:{block}K")
        };
        let files = format!("0:{files}");
        for chunk in users.chunks(USERS_PER_COMMAND) {
            steps.push(Step::run(argv(&[
                command("mmsetquota").as_str(),
                device,
                "--user",
                &chunk.join(","),
                "--block",
                &block,
                "--files",
                &files,
            ])));
        }
    }
    let released = config
        .release
        .iter()
        .filter(|user| !want.contains_key(*user));
    steps.extend(default_steps(device, explicit(&have, released)));
    Ok(steps)
}
