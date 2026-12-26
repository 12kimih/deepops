//! Project quotas: the total of a directory tree, on ext4 and XFS.

use std::collections::BTreeMap;

use ct_text::number;
use ct_text::text::{all_digits, lines, lstrip, words};

use super::commands::{Action, Step, argv, quotas_on, run, scan, xfs_quota};
use super::config::Config;
use super::levels::levels;
use super::report::{Kind, mounted, report};
use super::steps::refused_options;
use crate::fault::Error;

/// The type of a file system mounted with project quotas, or why it has none.
pub(super) fn required(mount: &str) -> Result<Kind, Error> {
    let found = mounted(mount)?;
    let (kind, options): (Kind, &[&str]) = match found.kind {
        Some(Kind::Ext4) => (Kind::Ext4, &["prjquota"]),
        Some(Kind::Xfs) => (Kind::Xfs, &["prjquota", "pquota", "pqnoenforce"]),
        _ => {
            return Err(Error::Refused(format!(
                "{mount} is {}; project quotas are set on ext4 and xfs",
                found.fstype
            )));
        }
    };
    if !found.has_any(options) {
        return Err(refused_options(mount, "prjquota"));
    }
    Ok(kind)
}

/// The project a directory belongs to.
fn project_of(path: &str) -> Result<Option<i64>, Error> {
    let said = run(&["lsattr", "-pd", path])?;
    let line = lstrip(&said);
    let digits = line.find(ct_text::chars::is_space);
    Ok(digits
        .and_then(|end| line.get(..end))
        .filter(|digits| all_digits(digits))
        .and_then(number::parse_int))
}

/// Makes a tree a project's, new files there inheriting it.
pub(super) fn set(mount: &str, path: &str, id: i64) -> Result<(), Error> {
    match required(mount)? {
        // BUG(port): xfs_quota splits its command at spaces: a path with one is another path.
        Kind::Xfs => xfs_quota(mount, &format!("project -s -p {path} {id}")).map(drop),
        _ => scan(&argv(&["chattr", "-R", "-p", &id.to_string(), "+P", path])),
    }
}

/// Sets a project's hard limit in KiB, 0 for none.
pub(super) fn limit(mount: &str, id: i64, hard: i64) -> Result<(), Error> {
    match required(mount)? {
        Kind::Xfs => xfs_quota(mount, &format!("limit -p bsoft=0 bhard={hard}k {id}")).map(drop),
        _ => run(&[
            "setquota",
            "-P",
            &id.to_string(),
            "0",
            &hard.to_string(),
            "0",
            "0",
            mount,
        ])
        .map(drop),
    }
}

/// What a project uses and may use, in KiB.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct Usage {
    pub(super) used: i64,
    pub(super) soft: i64,
    pub(super) hard: i64,
}

pub(super) fn usage(mount: &str, kind: Kind, id: i64) -> Result<Usage, Error> {
    if kind == Kind::Xfs {
        let said = xfs_quota(mount, &format!("quota -p -N -b {id}"))?;
        return Ok(xfs_usage(&said).unwrap_or_default());
    }
    let said = run(&["repquota", "-P", "-v", "-n", "-O", "csv", mount])?;
    let row = report(&said)?.get(&id.to_string()).copied();
    Ok(row.map_or_else(Usage::default, |row| Usage {
        used: row.blocks,
        soft: row.block_soft,
        hard: row.block_hard,
    }))
}

/// The figures of `xfs_quota`'s line: the device, then used, soft and hard. A device name longer
/// than its column ends its line and the figures follow on the next.
fn xfs_usage(said: &str) -> Option<Usage> {
    let mut device = None;
    for line in lines(said) {
        let mut fields = words(line);
        let figures_first = fields.first().is_some_and(|first| all_digits(first));
        if fields.len() == 1 && !figures_first {
            device = fields.pop();
            continue;
        }
        if let Some(name) = device.take().filter(|_| figures_first) {
            fields.insert(0, name);
        }
        if let [name, figures @ ..] = fields.as_slice()
            && let [used, soft, hard, ..] = figures
            && !all_digits(name)
            && [used, soft, hard]
                .into_iter()
                .all(|field| all_digits(field))
        {
            let figure = |text: &str| number::parse_int(text).unwrap_or(i64::MAX);
            return Some(Usage {
                used: figure(used),
                soft: figure(soft),
                hard: figure(hard),
            });
        }
    }
    None
}

/// The trees of each project of a file system. One id may cover several, one budget for them
/// together; trees of one id that name different limits are refused.
pub(super) fn groups(config: &Config) -> Result<BTreeMap<(&str, i64), Vec<&str>>, Error> {
    let mut groups: BTreeMap<(&str, i64), Vec<&str>> = BTreeMap::new();
    for (path, project) in &config.projects {
        let group = (project.filesystem.as_str(), project.id);
        let trees = groups.entry(group).or_default();
        trees.push(path);
        let first = trees.first().and_then(|first| config.projects.get(*first));
        if first.is_some_and(|first| first.limit != project.limit) {
            return Err(Error::Refused(format!(
                "project {} on {}: its trees name different limits ({})",
                project.id,
                project.filesystem,
                trees.join(", ")
            )));
        }
    }
    Ok(groups)
}

/// The steps that make each configured project's trees and limit.
pub(super) fn steps(config: &Config) -> Result<Vec<Step>, Error> {
    groups(config)?;
    let (mut steps, mut looked_at, mut limited) = (Vec::new(), Vec::new(), Vec::new());
    for (path, project) in &config.projects {
        let (mount, id) = (project.filesystem.as_str(), project.id);
        let hard = levels(path, &project.limit, config, None, 1)?.block_hard;
        let kind = required(mount)?;
        if kind == Kind::Ext4 && !looked_at.contains(&mount) {
            looked_at.push(mount);
            if !quotas_on("-pP", mount)? {
                steps.push(Step::run(argv(&["quotaon", "-P", mount])));
            }
        }
        if project_of(path)? != Some(id) {
            steps.push(Step {
                text: format!("make {path} project {id}"),
                action: Action::SetProject {
                    mount: mount.to_owned(),
                    path: path.clone(),
                    id,
                },
            });
        }
        if limited.contains(&(mount, id)) {
            continue;
        }
        let has = usage(mount, kind, id)?;
        if (has.soft, has.hard) != (0, hard) {
            limited.push((mount, id));
            steps.push(Step {
                text: format!("limit project {id} ({path}) to {hard} KiB"),
                action: Action::LimitProject {
                    mount: mount.to_owned(),
                    id,
                    hard,
                },
            });
        }
    }
    Ok(steps)
}

/// The steps that lift each configured project's limit; its tree and its data stay.
pub(super) fn remove_steps(config: &Config) -> Result<Vec<Step>, Error> {
    let mut steps = Vec::new();
    for (path, project) in &config.projects {
        let (mount, id) = (project.filesystem.as_str(), project.id);
        let kind = match required(mount) {
            Ok(kind) => kind,
            // Its quotas are off already: no limit is left to lift.
            Err(Error::Refused(_)) => continue,
            Err(error) => return Err(error),
        };
        let has = usage(mount, kind, id)?;
        if has.soft != 0 || has.hard != 0 {
            steps.push(Step {
                text: format!("lift the limit of project {id} ({path})"),
                action: Action::LimitProject {
                    mount: mount.to_owned(),
                    id,
                    hard: 0,
                },
            });
        }
    }
    Ok(steps)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_long_device_name_puts_the_figures_on_the_next_line() {
        let expected = Usage {
            used: 2048,
            soft: 0,
            hard: 9,
        };
        let one = "/dev/sdc1 2048 0 9 00 [--------] /scratch\n";
        let two = "/dev/mapper/vg0-scratch\n              2048 0 9 00 [--------] /scratch\n";
        assert_eq!(xfs_usage(one), Some(expected));
        assert_eq!(xfs_usage(two), Some(expected));
        assert_eq!(xfs_usage("2048 0 9 00 [--------] /scratch\n"), None);
    }
}
