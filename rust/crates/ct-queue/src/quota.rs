//! Quotas of GPUs: which `QoS` have one, which accounts are teams, who is in which and what each
//! holds now. The one reading of them, for `sq`, `qos`, `usage` and the messages.

use std::collections::{BTreeMap, BTreeSet};

use ct_slurm::Reply;
use ct_slurm::order::SiteOrder;
use ct_slurm::states::JobState;
use ct_slurm::tres::{Tres, listed};
use ct_term::grid::{Cell, Column, Grid};
use ct_term::measure::width;
use ct_term::palette::Role;
use ct_term::theme::{NONE, Style, Theme, piece};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::float;
use indexmap::IndexMap;

use crate::draw::framed;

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

/// The quota of each GPU column of a `QoS`.
pub fn gpu_limits(qos: &Json) -> IndexMap<String, i64> {
    let total = listed(qos.dig(&["limits", "max", "tres", "total"]));
    let column =
        |(tres, count): (String, Json)| Some((gpu_column(&tres)?.to_owned(), count.as_int()?));
    total.into_iter().filter_map(column).collect()
}

/// GPUs by QoS and GPU column.
pub type GpusUsed = BTreeMap<(String, String), i64>;

/// The GPUs a job was given, by GPU column.
fn gpus_held(job: &Json) -> Vec<(String, i64)> {
    let tres = Tres::parse(job.get("tres_alloc_str").text());
    let held = tres
        .keys()
        .filter_map(|key| Some((gpu_column(key)?.to_owned(), tres.count(key))));
    held.collect()
}

/// The GPUs the jobs of each `QoS` hold now, by GPU column: the one count of a quota's use.
pub fn gpu_used<'j>(jobs: impl IntoIterator<Item = &'j Json>) -> GpusUsed {
    let mut used = BTreeMap::new();
    let holds = |job: &&Json| JobState::of(job.get("job_state")).holds();
    for job in jobs.into_iter().filter(holds) {
        for (column, n) in gpus_held(job) {
            *used
                .entry((job.get("qos").text().to_owned(), column))
                .or_insert(0) += n;
        }
    }
    used
}

/// The heading of a GPU type's columns, ANY for GPUs held without a type.
pub fn type_label(kind: &str) -> String {
    if kind.is_empty() {
        "ANY".to_owned()
    } else {
        kind.to_uppercase()
    }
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
            (Some(used), None) if used != 0 => Role::Text,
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

/// The `QoS` and GPU type a license counts, of the cluster's `QoS`: `<qos>_<GPU type>`, which the
/// accounting file's `qos_gpus` writes. None for any other.
fn counted<'l>(license: &'l str, tiers: &[&str]) -> Option<(&'l str, &'l str)> {
    let split = |qos: &&str| {
        let kind = license.strip_prefix(*qos)?.strip_prefix('_')?;
        (!kind.is_empty()).then_some((license.get(..qos.len())?, kind))
    };
    tiers
        .iter()
        .filter_map(split)
        .max_by_key(|(qos, _)| qos.len())
}

/// What a quota is of: an account, on a `QoS`.
type Key = (String, String);

/// A team's `QoS` and what its jobs hold of it now.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Row {
    pub team: String,
    pub qos: String,
    /// Its quota of every column shown, a limit or not.
    pub quotas: Vec<(String, Quota)>,
}

impl Row {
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

/// The teams of a cluster. A team is the account that holds a quota of GPUs, never the smaller
/// groups below it: an account below the root whose own limit counts GPUs of a `QoS`. Of accounts
/// one under another the topmost is the team.
#[derive(Debug, Clone, Default)]
pub struct Teams {
    /// In the site's order, by which each has its colour.
    pub names: Vec<String>,
    /// The GPU columns some quota names.
    pub columns: Vec<String>,
    pub rows: Vec<Row>,
    parent: IndexMap<String, String>,
    members: IndexMap<String, Vec<String>>,
    top: IndexMap<String, String>,
    limits: IndexMap<Key, IndexMap<String, i64>>,
}

impl Teams {
    /// Without a use for jobs that were not read.
    pub fn of(
        associations: Option<&Reply>,
        qos: Option<&Reply>,
        jobs: Option<&[Json]>,
        order: &SiteOrder,
    ) -> Self {
        let mut teams = Teams::default();
        let tiers = qos.map(Reply::records).unwrap_or_default();
        let tiers: Vec<&str> = tiers.iter().map(|qos| qos.get("name").text()).collect();
        let Some(associations) = associations.filter(|_| !tiers.is_empty()) else {
            return teams;
        };
        for record in associations.records() {
            let account = record.get("account").text().to_owned();
            let user = record.get("user").text();
            if !user.is_empty() {
                let accounts = teams.members.entry(user.to_owned()).or_default();
                accounts.push(account);
                continue;
            }
            let parent = record.get("parent_account").text().to_owned();
            for (tres, count) in listed(record.dig(&["max", "tres", "total"])) {
                let license = tres.strip_prefix("license/");
                let counted = license.and_then(|license| counted(license, &tiers));
                if let (Some((qos, kind)), Some(n), false) =
                    (counted, count.as_int(), parent.is_empty())
                {
                    let quota = (account.clone(), qos.to_owned());
                    let of = teams.limits.entry(quota).or_default();
                    of.insert(kind.to_owned(), n);
                }
            }
            teams.parent.insert(account, parent);
        }
        let holders: BTreeSet<&String> = teams.limits.keys().map(|(account, _)| account).collect();
        let top = teams.parent.keys().filter_map(|account| {
            let line = teams.line(account);
            let top = line.into_iter().rfind(|above| holders.contains(above))?;
            Some((account.clone(), top.clone()))
        });
        teams.top = top.collect();
        let names: BTreeSet<&String> = teams.top.values().collect();
        teams.names = names.into_iter().cloned().collect();
        teams.names.sort_by_cached_key(|name| order.account(name));

        teams
            .limits
            .sort_by_cached_key(|(account, qos), _| (order.qos(qos), order.account(account)));
        let columns: BTreeSet<&String> = teams.limits.values().flat_map(IndexMap::keys).collect();
        teams.columns = columns.into_iter().cloned().collect();
        teams
            .columns
            .sort_by_cached_key(|column| order.gpu_type(column));
        let used = jobs.map(|jobs| teams.held(jobs));
        let row = |(key, limits): (&Key, &IndexMap<String, i64>)| {
            let quota = |column: &String| {
                let held = |used: &BTreeMap<(Key, String), i64>| {
                    let held = used.get(&(key.clone(), column.clone()));
                    held.copied().unwrap_or(0)
                };
                let quota = Quota {
                    used: used.as_ref().map(held),
                    limit: limits.get(column).copied(),
                };
                (column.clone(), quota)
            };
            Row {
                team: key.0.clone(),
                qos: key.1.clone(),
                quotas: teams.columns.iter().map(quota).collect(),
            }
        };
        teams.rows = teams.limits.iter().map(row).collect();
        teams
    }

    /// The GPUs these jobs hold now of each quota, by GPU column.
    pub fn held<'j>(
        &self,
        jobs: impl IntoIterator<Item = &'j Json>,
    ) -> BTreeMap<(Key, String), i64> {
        let mut out = BTreeMap::new();
        let holding = |job: &&Json| JobState::of(job.get("job_state")).holds();
        for job in jobs.into_iter().filter(holding) {
            for account in self.line(job.get("account").text()) {
                let key = (account.clone(), job.get("qos").text().to_owned());
                if self.limits.contains_key(&key) {
                    for (column, n) in gpus_held(job) {
                        *out.entry((key.clone(), column)).or_insert(0) += n;
                    }
                }
            }
        }
        out
    }

    /// An account and those above it, the root aside, from it up.
    fn line(&self, account: &str) -> Vec<&String> {
        let mut out: Vec<&String> = Vec::new();
        let mut next = self.parent.get_key_value(account);
        while let Some((account, parent)) = next {
            if parent.is_empty() || out.contains(&account) {
                break;
            }
            out.push(account);
            next = self.parent.get_key_value(parent);
        }
        out
    }

    /// The teams a person's job on an account is of: the account's, or else the person's (an
    /// administrators' account is no team).
    pub fn of_job(&self, account: &str, user: &str) -> Vec<String> {
        let own = self.top.get(account).map(|team| vec![team.clone()]);
        own.unwrap_or_else(|| self.of_person(user))
    }

    /// The teams a person is in, in the site's order.
    pub fn of_person(&self, user: &str) -> Vec<String> {
        let accounts = self.members.get(user).into_iter().flatten();
        let own: BTreeSet<&String> = accounts
            .filter_map(|account| self.top.get(account))
            .collect();
        self.names
            .iter()
            .filter(|name| own.contains(name))
            .cloned()
            .collect()
    }

    /// Everybody of a team, in the order of their names, with their teams.
    pub fn people(&self) -> Vec<(&str, Vec<String>)> {
        let mut people: Vec<_> = self
            .members
            .keys()
            .map(|user| (user.as_str(), self.of_person(user)))
            .filter(|(_, teams)| !teams.is_empty())
            .collect();
        people.sort_unstable();
        people
    }
}

/// The cell of some teams in every table, each in its colour among the cluster's. An account
/// below a team, with a quota of its own, is no team and has none.
pub(crate) fn team_cell(names: &[String], own: &[String]) -> Cell {
    let mut cell = Vec::new();
    for name in own {
        if !cell.is_empty() {
            cell.push(piece(",", Role::Faint));
        }
        let place = names.iter().position(|known| known == name);
        let style = place.map_or(Role::Text.into(), Style::Team);
        cell.push((name.clone(), style));
    }
    if cell.is_empty() {
        cell.push(piece(NONE, Role::Faint));
    }
    cell
}

const TOTAL: Style = Style::Bold(Role::Sub);
const BAR: usize = 10;
const BAR_LEAST: usize = 3;

/// Per team, its quota of each GPU type and how much of it its jobs hold now, then the totals, of
/// the teams alone: an account below one has its part of the team's quota, not more. The reader's
/// own teams are marked. A `QoS` that all the quotas are of is named once, over the
/// table. None where no team has one.
pub fn show(
    theme: &Theme,
    names: &[String],
    rows: &[&Row],
    columns: &[String],
    mine: &[String],
) -> Option<String> {
    let tier = rows.first()?.qos.as_str();
    let several = rows.iter().any(|row| row.qos != tier);
    let of_column = |place: usize| {
        let quotas = rows.iter().filter_map(move |row| row.quotas.get(place));
        quotas.map(|(_, quota)| *quota)
    };
    let total = |place: usize| {
        let teams = rows.iter().filter(|row| names.contains(&row.team));
        let quotas = teams.filter_map(|row| row.quotas.get(place).map(|(_, quota)| *quota));
        let quotas: Vec<Quota> = quotas.collect();
        let limits: Vec<i64> = quotas.iter().filter_map(|quota| quota.limit).collect();
        Quota {
            used: quotas.iter().map(|quota| quota.used).sum(),
            limit: (!limits.is_empty()).then(|| limits.iter().sum()),
        }
    };
    let totals: Vec<Quota> = (0..columns.len()).map(total).collect();
    let widest = |(place, total): (usize, &Quota)| {
        let figures = of_column(place)
            .chain([*total])
            .map(|quota| width(&quota.figure()));
        figures.max().unwrap_or(0)
    };
    let figures: Vec<usize> = totals.iter().enumerate().map(widest).collect();
    let table = |bar: usize| {
        let heads = columns
            .iter()
            .map(|column| Column::left(type_label(if *column == ANY { "" } else { column })));
        let heads = std::iter::once(Column::left("TEAM"))
            .chain(several.then(|| Column::left("QOS")))
            .chain(heads);
        let mut grid = Grid::new(theme, heads.collect());
        for row in rows {
            let quotas = row.quotas.iter().zip(&figures);
            let quotas = quotas.map(|((_, quota), &figure)| quota.cell(theme, bar, figure));
            let head = std::iter::once(team_cell(names, std::slice::from_ref(&row.team)))
                .chain(several.then(|| vec![piece(&row.qos, Role::Sub)]));
            grid.framed_row(
                head.chain(quotas).collect(),
                framed(theme, mine.contains(&row.team)),
            );
        }
        grid.rule();
        let quotas = totals.iter().zip(&figures);
        let quotas = quotas.map(|(quota, &figure)| quota.cell(theme, bar, figure));
        let head = std::iter::once(vec![("total".to_owned(), TOTAL)])
            .chain(several.then(|| vec![(String::new(), TOTAL)]));
        grid.row(head.chain(quotas).collect());
        grid
    };
    let mut bar = BAR;
    let mut grid = table(bar);
    while grid.total() > theme.cols && bar >= BAR_LEAST {
        bar = if bar > BAR_LEAST { bar - 1 } else { 0 };
        grid = table(bar);
    }
    let of = if several {
        "GPU quota in use".to_owned()
    } else {
        format!("GPU quota in use on {tier}")
    };
    Some(grid.render("Teams", &[piece(of, Role::Sub)]) + "\n")
}
