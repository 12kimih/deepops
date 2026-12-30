//! Quotas of GPUs: which `QoS` have one, which accounts are teams, who is in which and what each
//! holds now. The one reading of them, for `sq`, `qos`, `usage` and the messages.

use std::collections::{BTreeMap, BTreeSet};

use ct_slurm::Reply;
use ct_slurm::order::{SiteOrder, qos_tier};
use ct_slurm::read::num;
use ct_slurm::states::JobState;
use ct_slurm::tres::{Tres, listed};
use ct_term::grid::{Cell, Column, Grid};
use ct_term::measure::width;
use ct_term::palette::Role;
use ct_term::theme::{NONE, Piece, Style, Theme, piece};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::float;
use indexmap::IndexMap;

use crate::draw::{framed, type_label};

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

/// The GPUs a job was given, by GPU column.
fn gpus_held(job: &Json) -> Vec<(String, i64)> {
    let tres = Tres::parse(job.get("tres_alloc_str").text());
    let held = tres
        .keys()
        .filter_map(|key| Some((gpu_column(key)?.to_owned(), tres.count(key))));
    held.collect()
}

/// The GPUs the jobs of each `QoS` hold now, by GPU column: the one count of a quota's use.
pub fn gpu_used(jobs: &Reply) -> GpusUsed {
    let mut used = BTreeMap::new();
    for job in jobs
        .records()
        .iter()
        .filter(|job| JobState::of(job.get("job_state")).holds())
    {
        for (column, n) in gpus_held(job) {
            *used
                .entry((job.get("qos").text().to_owned(), column))
                .or_insert(0) += n;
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

/// The `QoS` and GPU type a license counts, of the cluster's `QoS`: `<qos>_<GPU type>`, which the
/// accounting file's `qos_gpus` writes. None for any other.
fn counted<'l>(license: &'l str, tiers: &IndexMap<String, Class>) -> Option<(&'l str, &'l str)> {
    let split = |qos: &String| {
        let kind = license.strip_prefix(qos.as_str())?.strip_prefix('_')?;
        (!kind.is_empty()).then_some((license.get(..qos.len())?, kind))
    };
    tiers
        .keys()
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
    /// The quota is the account's own limit, not a `QoS`'s.
    pub by_account: bool,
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
/// groups below it: an account below the root whose own limit counts GPUs of a `QoS`, or that
/// grants a `QoS` with a GPU quota of its own that its parent does not. Of accounts one under
/// another the topmost is the team.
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
    own: IndexMap<String, String>,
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
        let tiers = classes(qos);
        let Some(associations) = associations.filter(|_| !tiers.is_empty()) else {
            return teams;
        };
        let mut grants: IndexMap<String, BTreeSet<&str>> = IndexMap::new();
        let mut quotas: IndexMap<Key, IndexMap<String, i64>> = IndexMap::new();
        for record in associations.records() {
            let account = record.get("account").text().to_owned();
            let user = record.get("user").text();
            if !user.is_empty() {
                let accounts = teams.members.entry(user.to_owned()).or_default();
                accounts.push(account);
                continue;
            }
            let parent = record.get("parent_account").text().to_owned();
            let granted = record.get("qos").items().iter().map(Json::text).collect();
            grants.insert(account.clone(), granted);
            for (tres, count) in listed(record.dig(&["max", "tres", "total"])) {
                let license = tres.strip_prefix("license/");
                let counted = license.and_then(|license| counted(license, &tiers));
                if let (Some((qos, kind)), Some(n), false) =
                    (counted, count.as_int(), parent.is_empty())
                {
                    let of = quotas.entry((account.clone(), qos.to_owned())).or_default();
                    of.insert(kind.to_owned(), n);
                }
            }
            teams.parent.insert(account, parent);
        }
        for (account, parent) in teams.parent.iter().filter(|(_, parent)| !parent.is_empty()) {
            let above = grants.get(parent);
            for qos in grants.get(account).into_iter().flatten() {
                let new = above.is_none_or(|above| !above.contains(qos));
                if new && tiers.get(*qos).is_some_and(|class| class.team) {
                    let holder = teams.own.entry((*qos).to_owned());
                    holder.or_insert_with(|| account.clone());
                }
            }
        }
        let holders: BTreeSet<&String> = quotas
            .keys()
            .map(|(account, _)| account)
            .chain(teams.own.values())
            .collect();
        let top = teams.parent.keys().filter_map(|account| {
            let line = teams.line(account);
            let top = line.into_iter().rfind(|above| holders.contains(above))?;
            Some((account.clone(), top.clone()))
        });
        teams.top = top.collect();
        let names: BTreeSet<&String> = teams.top.values().collect();
        teams.names = names.into_iter().cloned().collect();
        teams.names.sort_by_cached_key(|name| order.account(name));

        // An account's own limit goes over that of a QoS of its own, of the same tier.
        let by_account: BTreeSet<Key> = quotas.keys().cloned().collect();
        for (qos, account) in &teams.own {
            let tier = (account.clone(), qos_tier(qos).to_owned());
            if let Some(class) = tiers.get(qos).filter(|_| !by_account.contains(&tier)) {
                let limits = quotas.entry((account.clone(), qos.clone()));
                limits.or_insert_with(|| class.limits.clone());
            }
        }
        teams.limits = quotas;
        teams
            .limits
            .sort_by_cached_key(|(account, qos), _| (order.qos(qos), order.account(account)));
        let columns: BTreeSet<&String> = teams.limits.values().flat_map(IndexMap::keys).collect();
        teams.columns = columns.into_iter().cloned().collect();
        teams
            .columns
            .sort_by_cached_key(|column| order.gpu_type(column));
        let used = jobs.map(|jobs| teams.held(jobs));
        // The account's limit counts by a license, which jobs submitted on a former QoS of the
        // team have none of: as they run it is set lower by what they hold, and the team's
        // quota is the two together.
        let on_former = |job: &&Json| teams.former(job.get("qos").text());
        let former = teams.held(jobs.unwrap_or_default().iter().filter(on_former));
        let row = |(key, limits): (&Key, &IndexMap<String, i64>)| Row {
            team: key.0.clone(),
            qos: key.1.clone(),
            quotas: teams
                .columns
                .iter()
                .map(|column| {
                    let held = |used: &BTreeMap<(Key, String), i64>| {
                        used.get(&(key.clone(), column.clone()))
                            .copied()
                            .unwrap_or(0)
                    };
                    let more = if by_account.contains(key) {
                        held(&former)
                    } else {
                        0
                    };
                    let quota = Quota {
                        used: used.as_ref().map(held),
                        limit: limits.get(column).map(|limit| limit + more),
                    };
                    (column.clone(), quota)
                })
                .collect(),
            by_account: by_account.contains(key),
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
        for job in jobs {
            if !JobState::of(job.get("job_state")).holds() {
                continue;
            }
            let qos = job.get("qos").text();
            let mut of: BTreeSet<Key> = self
                .line(job.get("account").text())
                .into_iter()
                .map(|account| (account.clone(), qos.to_owned()))
                .collect();
            // A QoS of a team's own counts for it whatever the job's account.
            if let Some(team) = self.own.get(qos) {
                of.insert((team.clone(), qos.to_owned()));
                of.insert((team.clone(), qos_tier(qos).to_owned()));
            }
            of.retain(|key| self.limits.contains_key(key));
            if of.is_empty() {
                continue;
            }
            for (column, n) in gpus_held(job) {
                for key in &of {
                    *out.entry((key.clone(), column.clone())).or_insert(0) += n;
                }
            }
        }
        out
    }

    /// Whether the `QoS` is one of a team's own, of a tier whose quota is the account's now.
    fn former(&self, qos: &str) -> bool {
        let tier = qos_tier(qos);
        let team = self.own.get(qos).filter(|_| qos != tier);
        team.is_some_and(|team| self.limits.contains_key(&(team.clone(), tier.to_owned())))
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

    /// The team a job of an account is of, "" for none.
    pub fn of_account(&self, account: &str) -> &str {
        self.top.get(account).map_or("", String::as_str)
    }

    /// The teams a person is in, in the site's order. The person's, not a job's: one who also
    /// submits under an administrators' account still has a team.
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

/// A team's name in a cell of its own: filled with its colour.
fn badge(theme: &Theme, names: &[String], name: &str) -> Piece {
    match names.iter().position(|known| known == name) {
        Some(place) if theme.depth.is_some() => (format!(" {name} "), Style::Filled(place)),
        _ => piece(name, Role::Text),
    }
}

/// The teams a person is in as a cell.
pub(crate) fn badges(theme: &Theme, names: &[String], own: &[String]) -> Cell {
    let mut cell = Vec::new();
    for name in own {
        if !cell.is_empty() {
            let between = if theme.depth.is_some() { " " } else { "," };
            cell.push((between.to_owned(), Style::Plain));
        }
        cell.push(badge(theme, names, name));
    }
    if cell.is_empty() {
        cell.push(piece(NONE, Role::Faint));
    }
    cell
}

const TOTAL: Style = Style::Bold(Role::Sub);
const BAR: usize = 10;
const BAR_LEAST: usize = 3;

/// Per team, its quota of each GPU type and how much of it its jobs hold now, then the totals;
/// the reader's own teams marked. None where no team has one.
pub fn show(
    theme: &Theme,
    names: &[String],
    rows: &[&Row],
    columns: &[String],
    mine: &[String],
) -> Option<String> {
    rows.first()?;
    let of_column = |place: usize| {
        let quotas = rows.iter().filter_map(move |row| row.quotas.get(place));
        quotas.map(|(_, quota)| *quota)
    };
    let total = |place: usize| {
        let limits: Vec<i64> = of_column(place).filter_map(|quota| quota.limit).collect();
        Quota {
            used: of_column(place).map(|quota| quota.used).sum(),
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
        let heads = ["TEAM", "QOS"].map(Column::left).into_iter().chain(heads);
        let mut grid = Grid::new(theme, heads.collect());
        for row in rows {
            let quotas = row.quotas.iter().zip(&figures);
            let quotas = quotas.map(|((_, quota), &figure)| quota.cell(theme, bar, figure));
            let head = [
                vec![badge(theme, names, &row.team)],
                vec![piece(&row.qos, Role::Sub)],
            ];
            grid.framed_row(
                head.into_iter().chain(quotas).collect(),
                framed(theme, mine.contains(&row.team)),
            );
        }
        grid.rule();
        let quotas = totals.iter().zip(&figures);
        let quotas = quotas.map(|(quota, &figure)| quota.cell(theme, bar, figure));
        let head = [
            vec![("total".to_owned(), TOTAL)],
            vec![(String::new(), TOTAL)],
        ];
        grid.row(head.into_iter().chain(quotas).collect());
        grid
    };
    let mut bar = BAR;
    let mut grid = table(bar);
    while grid.total() > theme.cols && bar >= BAR_LEAST {
        bar = if bar > BAR_LEAST { bar - 1 } else { 0 };
        grid = table(bar);
    }
    Some(grid.render("Teams", &[piece("GPU quota in use", Role::Sub)]) + "\n")
}
