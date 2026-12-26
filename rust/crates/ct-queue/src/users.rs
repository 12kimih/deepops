//! Who holds what, and each team's quota.

use std::collections::BTreeSet;

use ct_site::rules::Order;
use ct_slurm::order::qos_place;
use ct_term::grid::{Cell, Column, Frame, Grid, Group};
use ct_term::measure::width;
use ct_term::palette::Role;
use ct_term::theme::{NONE, Style, Theme, piece};

use crate::draw::{framed, plural, type_label};
use crate::model::{Model, User, count};
use crate::quota::{ANY, Quota};
use crate::resources::{BAR, BAR_MIN, gib};

const TOTAL: Style = Style::Bold(Role::Sub);

fn figure(n: i64, style: impl Into<Style>) -> Cell {
    vec![(
        n.to_string(),
        if n == 0 {
            Role::Faint.into()
        } else {
            style.into()
        },
    )]
}

fn memory(mib: i64, style: impl Into<Style>) -> Cell {
    vec![(
        format!("{}G", gib(mib)),
        if mib == 0 {
            Role::Faint.into()
        } else {
            style.into()
        },
    )]
}

/// The GPU types with columns of their own: the cluster's, then "" for GPUs held without a
/// type, when some are.
fn kinds(model: &Model) -> Vec<String> {
    let mut kinds = if model.has_gres {
        model.gpu_types.clone()
    } else {
        Vec::new()
    };
    let untyped = model
        .users
        .iter()
        .flat_map(|user| user.gpus.values())
        .any(|held| held.contains_key(""));
    if !kinds.is_empty() && untyped {
        kinds.push(String::new());
    }
    kinds
}

/// Per user: who, their jobs by state, what they hold in Slurm's TRES order, and each GPU type
/// by the tier of the `QoS` it is held under, the share bar last.
pub(crate) fn show(theme: &Theme, model: &Model, with_teams: bool, order: &Order) -> String {
    let users = &model.users;
    if users.is_empty() {
        return theme.section("Users", 40, &[piece("nobody", Role::Faint)]) + "\n";
    }
    let kinds = kinds(model);
    // HIGH, held under a high QoS (the team's quota), and LOW, under a low one (preemptible),
    // always; any other by its own name while someone holds a GPU under it.
    let held = users
        .iter()
        .flat_map(|user| &user.gpus)
        .filter(|(_, held)| !held.is_empty())
        .map(|(tier, _)| tier.as_str());
    let tiers: BTreeSet<&str> = held.chain(["high", "low"]).collect();
    let mut tiers: Vec<&str> = tiers.into_iter().collect();
    tiers.sort_by_cached_key(|tier| qos_place(tier, &order.qos));
    let with_teams = with_teams && model.qos_read && !kinds.is_empty();

    let mut columns = vec![Column::left("USER").capped(16)];
    columns.extend(with_teams.then(|| Column::left("TEAM").capped(16)));
    columns.extend(["RUN", "PEND", "NODES", "CPU", "MEMORY"].map(Column::right));
    columns.extend(
        model
            .has_gres
            .then(|| Column::right(model.gres.to_uppercase())),
    );
    let mut groups = Vec::new();
    for kind in &kinds {
        groups.push(Group {
            label: type_label(kind),
            first: columns.len(),
            last: columns.len() + tiers.len() - 1,
        });
        columns.extend(tiers.iter().map(|tier| Column::right(tier.to_uppercase())));
    }
    let of_type = |user: &User, kind: &str, tier: &str| {
        user.gpus
            .get(tier)
            .and_then(|held| held.get(kind))
            .copied()
            .unwrap_or(0)
    };

    let mut grid = Grid::new(theme, columns)
        .tailed("SHARE", 15)
        .grouped(groups);
    let cluster = model.pools.cluster.total;
    let whole = if model.has_gres {
        cluster.gres
    } else {
        cluster.cpu
    };
    for user in users {
        let own = user.name == model.me;
        let name = match (own, user.running) {
            (true, _) => Style::Bold(Role::Own),
            (false, 0) => Role::Muted.into(),
            (false, _) => Role::Text.into(),
        };
        let mut cells: Vec<Cell> = vec![vec![(user.name.clone(), name)]];
        if with_teams {
            let teams = user.teams.join(",");
            cells.push(vec![if teams.is_empty() {
                piece(NONE, Role::Faint)
            } else {
                piece(teams, Role::Sub)
            }]);
        }
        cells.extend([
            figure(user.running, Role::Ok),
            figure(user.pending, Role::Warn),
            figure(count(user.nodes.len()), Role::Text),
            figure(user.held.cpu, Role::Text),
            memory(user.held.mem, Role::Text),
        ]);
        cells.extend(
            model
                .has_gres
                .then(|| figure(user.held.gres, Style::Bold(Role::Text))),
        );
        for kind in &kinds {
            for tier in &tiers {
                let n = of_type(user, kind, tier);
                cells.push(vec![if n == 0 {
                    piece(NONE, Role::Faint)
                } else {
                    piece(n.to_string(), Role::Text)
                }]);
            }
        }
        let share = if model.has_gres {
            user.held.gres
        } else {
            user.held.cpu
        };
        let percent = if whole == 0 {
            0
        } else {
            (100 * share + whole.div_euclid(2)).div_euclid(whole)
        };
        let fill = if own { Role::Own } else { Role::Part };
        let bar = theme.painted_bar(share, whole, 10, Some(fill.into()));
        let tail = format!(
            "{bar} {}",
            theme.paint(Role::Sub, &format!("{percent:>3}%"))
        );
        grid.framed_row(
            cells,
            Frame {
                tail,
                ..framed(theme, own)
            },
        );
    }
    grid.rule();
    let sum = |of: fn(&User) -> i64| users.iter().map(of).sum::<i64>();
    let total = |n: i64| vec![(n.to_string(), TOTAL)];
    let nodes: BTreeSet<&String> = users.iter().flat_map(|user| &user.nodes).collect();
    let mut cells: Vec<Cell> = vec![vec![("total".to_owned(), TOTAL)]];
    cells.extend(with_teams.then(|| vec![(String::new(), TOTAL)]));
    cells.extend([
        total(sum(|user| user.running)),
        total(sum(|user| user.pending)),
        total(count(nodes.len())),
        total(sum(|user| user.held.cpu)),
        memory(sum(|user| user.held.mem), TOTAL),
    ]);
    cells.extend(model.has_gres.then(|| total(sum(|user| user.held.gres))));
    for kind in &kinds {
        cells.extend(
            tiers
                .iter()
                .map(|tier| total(users.iter().map(|user| of_type(user, kind, tier)).sum())),
        );
    }
    grid.row(cells);
    let mut tally = vec![piece(
        format!("{} user{}", users.len(), plural(users.len())),
        Role::Sub,
    )];
    if !kinds.is_empty() && !model.qos_read {
        tally.push(piece("QoS unread: all shown as low", Role::Warn));
    }
    grid.render("Users", &tally) + "\n"
}

/// Per team, its high `QoS` quota of each GPU type and how much of it its jobs hold now, then the
/// totals. None when `QoS` was not read or no `QoS` is a team's.
pub(crate) fn show_teams(theme: &Theme, model: &Model) -> Option<String> {
    let columns: Vec<&String> = model
        .teams
        .first()?
        .quotas
        .iter()
        .map(|(column, _)| column)
        .collect();
    let of_column = |place: usize| {
        model
            .teams
            .iter()
            .filter_map(move |team| team.quotas.get(place))
            .map(|(_, quota)| *quota)
    };
    let total = |place: usize| {
        let limits: Vec<i64> = of_column(place).filter_map(|quota| quota.limit).collect();
        Quota {
            used: Some(of_column(place).filter_map(|quota| quota.used).sum()),
            limit: (!limits.is_empty()).then(|| limits.iter().sum()),
        }
    };
    let totals: Vec<Quota> = (0..columns.len()).map(total).collect();
    let figures: Vec<usize> = totals
        .iter()
        .enumerate()
        .map(|(place, total)| {
            of_column(place)
                .chain([*total])
                .map(|quota| width(&quota.figure()))
                .max()
                .unwrap_or(0)
        })
        .collect();
    let table = |bar: usize| {
        let heads = columns
            .iter()
            .map(|column| Column::left(type_label(if *column == ANY { "" } else { column })));
        let mut grid = Grid::new(
            theme,
            ["TEAM", "QOS"]
                .map(Column::left)
                .into_iter()
                .chain(heads)
                .collect(),
        );
        for team in &model.teams {
            let quotas = team
                .quotas
                .iter()
                .zip(&figures)
                .map(|((_, quota), &figure)| quota.cell(theme, bar, figure));
            grid.row(
                [
                    vec![piece(&team.team, Role::Text)],
                    vec![piece(&team.qos, Role::Sub)],
                ]
                .into_iter()
                .chain(quotas)
                .collect(),
            );
        }
        grid.rule();
        let quotas = totals
            .iter()
            .zip(&figures)
            .map(|(quota, &figure)| quota.cell(theme, bar, figure));
        grid.row(
            [
                vec![("total".to_owned(), TOTAL)],
                vec![(String::new(), TOTAL)],
            ]
            .into_iter()
            .chain(quotas)
            .collect(),
        );
        grid
    };
    let mut bar = BAR;
    let mut grid = table(bar);
    while grid.total() > theme.cols && bar >= BAR_MIN {
        bar = if bar > BAR_MIN { bar - 1 } else { 0 };
        grid = table(bar);
    }
    Some(grid.render("Teams", &[piece("high QoS quota in use", Role::Sub)]) + "\n")
}
