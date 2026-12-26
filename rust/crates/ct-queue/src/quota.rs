//! `QoS` as quotas: which are high, which are a team's, what they limit and what is in use. The
//! one reading of them, for sq's columns and the `qos` command.

use std::collections::{BTreeMap, BTreeSet};

use ct_slurm::Reply;
use ct_slurm::order::{GpuPlace, gpu_place, qos_place};
use ct_slurm::read::num;
use ct_slurm::states::JobState;
use ct_slurm::tres::{Tres, listed};
use ct_term::grid::Cell;
use ct_term::measure::width;
use ct_term::palette::Role;
use ct_term::theme::{NONE, Style, Theme, piece};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::float;
use ct_text::text::natural;
use indexmap::IndexMap;

/// The column of a quota on GPUs of every type together.
pub const ANY: &str = "any";

/// The GPU column a TRES counts in: its type, [`ANY`] for plain gres/gpu.
fn gpu_column(tres: &str) -> Option<&str> {
    if tres == "gres/gpu" {
        Some(ANY)
    } else {
        tres.strip_prefix("gres/gpu:")
    }
}

/// What a `QoS` is among the others.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Class {
    pub priority: i64,
    /// Its priority is above the lowest any `QoS` has: the tier that may preempt.
    pub high: bool,
    /// A high one with a GPU quota: the share of the GPUs one team holds.
    pub team: bool,
    /// Its quota (`GrpTRES`) of each GPU column.
    pub limits: IndexMap<String, i64>,
}

/// The quota of each GPU column of a `QoS`.
pub fn gpu_limits(qos: &Json) -> IndexMap<String, i64> {
    let total = listed(qos.dig(&["limits", "max", "tres", "total"]));
    let column =
        |(tres, count): (String, Json)| Some((gpu_column(&tres)?.to_owned(), count.as_int()?));
    total.into_iter().filter_map(column).collect()
}

/// The class of each `QoS`, by its name; none without a reply.
pub fn classes(qos: Option<&Reply>) -> IndexMap<String, Class> {
    let class = |qos: &Json| {
        let limits = gpu_limits(qos);
        let priority = num(qos.get("priority")).unwrap_or(0);
        (
            qos.get("name").text().to_owned(),
            Class {
                priority,
                limits,
                ..Class::default()
            },
        )
    };
    let mut rows: IndexMap<String, Class> = qos
        .map(Reply::records)
        .unwrap_or_default()
        .iter()
        .map(class)
        .collect();
    let floor = rows.values().map(|row| row.priority).min().unwrap_or(0);
    for row in rows.values_mut() {
        row.high = row.priority > floor;
        row.team = row.high && !row.limits.is_empty();
    }
    rows
}

/// GPUs by QoS and GPU column.
pub type GpusUsed = BTreeMap<(String, String), i64>;

/// The GPUs the jobs of each `QoS` hold now, by GPU column: the one count of a quota's use.
pub fn gpu_used(jobs: &Reply) -> GpusUsed {
    let mut used = BTreeMap::new();
    for job in jobs
        .records()
        .iter()
        .filter(|job| JobState::of(job.get("job_state")).holds())
    {
        let tres = Tres::parse(job.get("tres_alloc_str").text());
        for (key, column) in tres.keys().filter_map(|key| Some((key, gpu_column(key)?))) {
            *used
                .entry((job.get("qos").text().to_owned(), column.to_owned()))
                .or_insert(0) += tres.count(key);
        }
    }
    used
}

/// A quota and its use; None for no limit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Quota {
    pub used: Option<i64>,
    pub limit: Option<i64>,
}

impl Quota {
    /// USED/LIMIT. A limit of 0 is 0, barred, none at all "-"; a use not read is "-", never 0,
    /// which would read as free.
    pub fn figure(self) -> String {
        let shown = |n: Option<i64>| n.map_or_else(|| NONE.to_owned(), |n| n.to_string());
        format!("{}/{}", shown(self.used), shown(self.limit))
    }

    /// The quota as a cell of one shape in every row: its figure, right-aligned so that a
    /// column's bars line up, then a trough filled by the load.
    pub fn cell(self, theme: &Theme, bar: usize, figure_width: usize) -> Cell {
        let shown = self.figure();
        let role = match (self.used, self.limit) {
            (None, _) | (_, None) => Role::Faint,
            // Held past a quota barred since.
            (Some(used), Some(0)) if used != 0 => Role::Crit,
            (Some(_), Some(0)) => Role::Faint,
            (Some(used), Some(limit)) => Theme::load(float(used), float(limit)),
        };
        let mut cell = vec![piece(
            format!(
                "{}{shown}",
                " ".repeat(figure_width.saturating_sub(width(&shown)))
            ),
            role,
        )];
        if bar > 0 {
            cell.push((" ".to_owned(), Style::Plain));
            match (self.used, self.limit) {
                (Some(used), Some(limit)) if limit != 0 => {
                    cell.extend(theme.bar(used, limit, bar, None));
                }
                _ => cell.push(piece(theme.glyphs.empty.repeat(bar), Role::Rule)),
            }
        }
        cell
    }
}

/// The accounts of the associations: each one's parent and the `QoS` it grants.
struct Accounts<'a> {
    parent: IndexMap<&'a str, &'a str>,
    grants: IndexMap<&'a str, BTreeSet<&'a str>>,
}

impl<'a> Accounts<'a> {
    fn of(associations: &'a Reply) -> Self {
        let mut accounts = Accounts {
            parent: IndexMap::new(),
            grants: IndexMap::new(),
        };
        for record in associations
            .records()
            .iter()
            .filter(|record| !record.get("user").truthy())
        {
            let account = record.get("account").text();
            accounts
                .parent
                .insert(account, record.get("parent_account").text());
            accounts.grants.insert(
                account,
                record.get("qos").items().iter().map(Json::text).collect(),
            );
        }
        accounts
    }

    fn parent(&self, account: &str) -> &'a str {
        self.parent.get(account).copied().unwrap_or_default()
    }

    /// The `QoS` an account grants that its parent does not.
    fn own(&self, account: &str) -> Vec<&'a str> {
        let above = self.grants.get(self.parent(account));
        let granted = self.grants.get(account).into_iter().flatten();
        granted
            .filter(|qos| above.is_none_or(|above| !above.contains(*qos)))
            .copied()
            .collect()
    }

    /// Whether an account is a team or below one: a team is an account below the root that
    /// grants a team's `QoS` its parent does not.
    fn in_team(&self, account: &str, classes: &IndexMap<String, Class>) -> bool {
        let mut seen = BTreeSet::new();
        let mut account = account;
        while !account.is_empty()
            && !self.parent(account).is_empty()
            && seen.insert(account.to_owned())
        {
            if self
                .own(account)
                .into_iter()
                .any(|qos| classes.get(qos).is_some_and(|class| class.team))
            {
                return true;
            }
            account = self.parent(account);
        }
        false
    }
}

/// Each person's own accounts inside a team, in the site's order. The person's, not a job's: a
/// job under another account still shows the team the `QoS` belongs to.
pub fn teams_of_people(
    associations: &Reply,
    classes: &IndexMap<String, Class>,
    order: &[String],
) -> BTreeMap<String, Vec<String>> {
    let accounts = Accounts::of(associations);
    let mut found: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for record in associations.records() {
        let (user, account) = (record.get("user").text(), record.get("account").text());
        if !user.is_empty() && accounts.in_team(account, classes) {
            found
                .entry(user.to_owned())
                .or_default()
                .insert(account.to_owned());
        }
    }
    let sorted = |accounts: BTreeSet<String>| {
        let mut accounts: Vec<String> = accounts.into_iter().collect();
        accounts.sort_by_key(|account| ct_site::facts::place(account, order));
        accounts
    };
    found
        .into_iter()
        .map(|(user, accounts)| (user, sorted(accounts)))
        .collect()
}

/// A team's `QoS` and what its jobs hold of it now.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Team {
    pub team: String,
    pub qos: String,
    /// Its quota of every column shown, a limit or not.
    pub quotas: Vec<(String, Quota)>,
}

impl Team {
    pub fn to_json(&self) -> Json {
        let quota = |(column, quota): &(String, Quota)| {
            (
                column.clone(),
                object([("used", quota.used.into()), ("limit", quota.limit.into())]),
            )
        };
        let gpu: Map = self.quotas.iter().map(quota).collect();
        object([
            ("team", self.team.as_str().into()),
            ("qos", self.qos.as_str().into()),
            ("gpu", Json::Map(gpu)),
        ])
    }
}

/// The quota of each team's `QoS`, in the site's order.
pub fn of_teams(
    associations: &Reply,
    classes: &IndexMap<String, Class>,
    used: &GpusUsed,
    order: &[String],
) -> Vec<Team> {
    let accounts = Accounts::of(associations);
    let mut team_of: IndexMap<&str, &str> = IndexMap::new();
    for account in accounts
        .grants
        .keys()
        .filter(|account| !accounts.parent(account).is_empty())
    {
        for qos in accounts.own(account) {
            team_of.entry(qos).or_insert(account);
        }
    }
    let teams = || classes.iter().filter(|(_, class)| class.team);
    let mut columns: Vec<&String> = teams().flat_map(|(_, class)| class.limits.keys()).collect();
    columns.sort_by_cached_key(|column| -> GpuPlace { gpu_place(column) });
    columns.dedup();
    let quota = |qos: &str, class: &Class, column: &String| {
        let used = used
            .get(&(qos.to_owned(), column.clone()))
            .copied()
            .unwrap_or(0);
        (
            column.clone(),
            Quota {
                used: Some(used),
                limit: class.limits.get(column).copied(),
            },
        )
    };
    let mut rows: Vec<Team> = teams()
        .filter_map(|(qos, class)| {
            let team = team_of.get(qos.as_str())?;
            let quotas = columns
                .iter()
                .map(|column| quota(qos, class, column))
                .collect();
            Some(Team {
                team: (*team).to_owned(),
                qos: qos.clone(),
                quotas,
            })
        })
        .collect();
    rows.sort_by_cached_key(|row| (qos_place(&row.qos, order), natural(&row.team)));
    rows
}
