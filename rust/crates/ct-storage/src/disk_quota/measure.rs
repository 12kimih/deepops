//! Usage and limits as metrics.

use indexmap::IndexMap;

use ct_prom::textfile::Series;
use ct_text::number::{float_repr, truncate};

use super::config::{Config, People};
use super::levels::{Levels, levels, wanted};
use super::projects::{groups, required, usage};
use super::report::{Account, Kind, held, left_as_is, mounted};
use super::{Values, scale};
use crate::fault::Error;

/// The metrics, and the accounts left as they are on each file system.
#[derive(Debug, Clone, Default)]
pub(super) struct Measured {
    pub(super) values: Values,
    pub(super) left: IndexMap<String, Vec<String>>,
}

/// A figure as it is written.
struct Figure(String);

impl From<i64> for Figure {
    fn from(value: i64) -> Self {
        Figure(value.to_string())
    }
}

impl From<f64> for Figure {
    fn from(value: f64) -> Self {
        Figure(float_repr(value))
    }
}

impl From<bool> for Figure {
    fn from(value: bool) -> Self {
        i64::from(value).into()
    }
}

impl Measured {
    fn put(&mut self, name: &str, labels: &[(&str, &str)], value: impl Into<Figure>) {
        self.values
            .insert(Series::new(name, labels), value.into().0);
    }

    /// The temporary limits: exported while configured, ended or not, so that one past its end
    /// is seen.
    fn temporary(&mut self, mount: &str, people: &People) {
        for (user, limit) in people {
            let labels = [("filesystem", mount), ("user", user.as_str())];
            if let Some(exception) = limit.exception {
                self.put("disk_quota_exception_factor", &labels, exception.factor);
                self.put(
                    "disk_quota_exception_from_timestamp_seconds",
                    &labels,
                    exception.from,
                );
                self.put(
                    "disk_quota_exception_until_timestamp_seconds",
                    &labels,
                    exception.until,
                );
            }
            if let Some(increase) = limit.increase {
                self.put("disk_quota_increase_bytes", &labels, increase.bytes);
                if increase.ends != 0 {
                    self.put(
                        "disk_quota_increase_until_timestamp_seconds",
                        &labels,
                        increase.ends,
                    );
                }
            }
        }
    }

    fn account(
        &mut self,
        mount: &str,
        user: &str,
        account: &Account,
        want: Option<(&Levels, i64)>,
    ) {
        let labels = [("filesystem", mount), ("user", user)];
        let row = account.row;
        self.put(
            "disk_quota_used_bytes",
            &labels,
            row.blocks.saturating_mul(1024),
        );
        self.put("disk_quota_used_inodes", &labels, row.files);
        let shown = want.map_or(
            Levels {
                block_warn: 0,
                block_hard: row.block_hard,
                file_warn: 0,
                file_hard: row.file_hard,
            },
            |(levels, _)| *levels,
        );
        // Announced, or due and not set yet: when the kernel holds it.
        if let Some((_, from)) =
            want.filter(|_| (row.block_hard, row.file_hard) != (shown.block_hard, shown.file_hard))
        {
            self.put("disk_quota_limit_from_timestamp_seconds", &labels, from);
        }
        for (kind, blocks, files) in [
            ("warn", shown.block_warn, shown.file_warn),
            ("hard", shown.block_hard, shown.file_hard),
        ] {
            let labels = [("kind", kind), ("filesystem", mount), ("user", user)];
            if blocks != 0 {
                self.put(
                    "disk_quota_limit_bytes",
                    &labels,
                    blocks.saturating_mul(1024),
                );
            }
            if files != 0 {
                self.put("disk_quota_limit_inodes", &labels, files);
            }
        }
    }

    /// One series an id, its trees together: each would show the id's whole use.
    fn projects(&mut self, config: &Config) -> Result<(), Error> {
        for ((mount, id), trees) in groups(config)? {
            let has = usage(mount, required(mount)?, id)?;
            let first = trees.first().and_then(|first| {
                let project = config.projects.get(*first)?;
                Some(levels(first, &project.limit, config, None, 1))
            });
            let warn = first.transpose()?.map_or(0, |levels| levels.block_warn);
            let (named, id) = (trees.join(", "), id.to_string());
            let labels = [
                ("filesystem", mount),
                ("project", &named),
                ("project_id", &id),
            ];
            self.put(
                "disk_quota_project_used_bytes",
                &labels,
                has.used.saturating_mul(1024),
            );
            let projects = trees.iter().filter_map(|tree| config.projects.get(*tree));
            for owner in projects.flat_map(|project| &project.owners) {
                let labels = [
                    ("filesystem", mount),
                    ("project", named.as_str()),
                    ("owner", owner),
                ];
                self.put("disk_quota_project_owner", &labels, 1);
            }
            for (kind, blocks) in [("warn", warn), ("hard", has.hard)] {
                if blocks != 0 {
                    let labels = [&[("kind", kind)], labels.as_slice()].concat();
                    self.put(
                        "disk_quota_project_limit_bytes",
                        &labels,
                        blocks.saturating_mul(1024),
                    );
                }
            }
        }
        Ok(())
    }
}

/// Usage and limits from one read of each file system's quotas: each configured limit's levels,
/// announced or enforced, and any other hard limit as the kernel holds it.
pub(super) fn measure(config: &Config, now: f64) -> Result<Measured, Error> {
    let mut out = Measured::default();
    for (mount, people) in &config.filesystems {
        let found = mounted(mount)?;
        let block_kib = if found.kind == Some(Kind::Gpfs) {
            scale::ready(mount, &found.device)?
        } else {
            1
        };
        let want = wanted(people, config, Some(now), block_kib)?;
        out.temporary(mount, people);
        let have = held(mount, config)?;
        let left = left_as_is(&have, config, mount);
        for user in &left {
            let labels = [("filesystem", mount.as_str()), ("user", user)];
            out.put("disk_quota_left_as_is", &labels, 1);
        }
        if !left.is_empty() {
            out.left.insert(mount.clone(), left);
        }
        for (user, account) in &have {
            let from = people.get(user).map_or(0, |limit| limit.from);
            out.account(
                mount,
                user,
                account,
                want.get(user).map(|want| (want, from)),
            );
        }
    }
    out.projects(config)?;
    for mount in config.filesystems.keys() {
        out.put(
            "disk_quota_filesystem_reported",
            &[("filesystem", mount)],
            !config.unreported.contains(mount),
        );
    }
    out.put(
        "disk_quota_last_success_timestamp_seconds",
        &[],
        truncate(now),
    );
    Ok(out)
}
