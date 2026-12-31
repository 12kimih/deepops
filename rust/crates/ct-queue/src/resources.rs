//! What each pool and node has, holds and has left.

use std::collections::BTreeSet;

use ct_term::grid::{Cell, Column, Frame, Grid, Group, Spare};
use ct_term::palette::Role;
use ct_term::theme::{Piece, Style, Theme, piece};
use ct_text::number::float;

use crate::draw::framed;
use crate::model::Model;
use crate::pools::{Kind, Row, number, occupied, widest};

/// The widest a bar gets, and the narrowest before the bars go.
pub(crate) const BAR: usize = 10;
pub(crate) const BAR_MIN: usize = 4;
pub(crate) const NAME_MAX: usize = 30;
/// --detail can make a state long.
const STATE_MAX: usize = 22;

/// The table's layouts (--view).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Layout {
    /// Pools, each with its nodes.
    Grouped,
    Partitions,
    Nodes,
    Gpus,
}

/// How the table is asked for.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Asked {
    pub(crate) layout: Layout,
    /// Break each pool into the partitions it is split across.
    pub(crate) split: bool,
    /// Slurm's full states.
    pub(crate) detail: bool,
    /// The nodes of pools without GPUs too, on a cluster that has some.
    pub(crate) cpu_nodes: bool,
}

pub(crate) fn gib(mib: i64) -> i64 {
    (mib + 512).div_euclid(1024)
}

/// A line of the table: a row with the tree before it, or a rule.
type Line<'a> = Option<(String, &'a Row)>;

/// The rows for a layout.
fn lines<'a>(theme: &Theme, model: &'a Model, nodes: &'a [Row], asked: Asked) -> Vec<Line<'a>> {
    let glyphs = theme.glyphs;
    let mut lines: Vec<Line<'_>> = vec![Some((String::new(), &model.pools.cluster))];
    let plain = |row: &'a Row| Some((String::new(), row));
    if asked.layout == Layout::Nodes {
        lines.push(None);
        lines.extend(nodes.iter().map(plain));
        return lines;
    }
    let tree = |lines: &mut Vec<Line<'a>>, trunk: &str, rows: &'a [Row]| {
        let shown: Vec<&Row> = rows
            .iter()
            .filter(|row| row.shown(&model.filters))
            .collect();
        for (i, row) in shown.iter().enumerate() {
            let branch = if i + 1 == shown.len() {
                glyphs.end
            } else {
                glyphs.tee
            };
            lines.push(Some((format!("{trunk}{branch}"), row)));
        }
    };
    let on: Vec<BTreeSet<&str>> = model
        .pools
        .families
        .iter()
        .map(|family| family.nodes.iter().map(|row| row.name.as_str()).collect())
        .collect();
    for (family, own) in model.pools.families.iter().zip(&on) {
        let Some((first, first_nodes)) = family.partitions.first() else {
            continue;
        };
        let grouped = asked.layout != Layout::Partitions;
        if grouped
            && model.filters.by_nodes()
            && !family.nodes.iter().any(|row| row.shown(&model.filters))
        {
            continue;
        }
        lines.push(None);
        let pool = family.row.as_ref().unwrap_or(first);
        // One whose nodes all stand in smaller pools, as one for jobs without GPUs over those of
        // each GPU type, names none of them again.
        let smaller = on
            .iter()
            .filter(|o| o.len() < own.len() && o.is_subset(own));
        let with_nodes = grouped
            && (asked.cpu_nodes || !model.has_gres || pool.total.gres > 0)
            && smaller.flatten().copied().collect::<BTreeSet<_>>() != *own;
        lines.push(plain(pool));
        if family.row.is_none() {
            // A pool of one partition is that partition.
            if with_nodes {
                tree(&mut lines, "", first_nodes);
            }
        } else if asked.split {
            for (i, (partition, nodes)) in family.partitions.iter().enumerate() {
                let last = i + 1 == family.partitions.len();
                lines.push(Some((
                    if last { glyphs.end } else { glyphs.tee }.to_owned(),
                    partition,
                )));
                if with_nodes {
                    tree(
                        &mut lines,
                        if last { glyphs.gap } else { glyphs.pipe },
                        nodes,
                    );
                }
            }
        } else if with_nodes {
            tree(&mut lines, "", &family.nodes);
        }
    }
    lines
}

fn state_role(class: &str) -> Role {
    match class {
        "idle" => Role::Ok,
        "maint" | "drain" => Role::Hot,
        "down" => Role::Crit,
        _ => Role::Sub,
    }
}

fn name_style(row: &Row, prefix: &str) -> Style {
    match row.kind {
        Kind::Cluster => Style::Bold(Role::Text),
        Kind::Partition if !prefix.is_empty() => Role::Part.into(),
        Kind::Family | Kind::Partition => Style::Bold(Role::Part),
        Kind::Node if row.mine => Style::Bold(Role::Node),
        Kind::Node => Role::Node.into(),
    }
}

/// A count, faint when 0; blank for a row that has none.
fn counted(n: Option<i64>, role: Role) -> Cell {
    vec![n.map_or_else(Piece::default, |n| {
        piece(n.to_string(), if n == 0 { Role::Faint } else { role })
    })]
}

/// A column of USED/TOTAL figures, lined up over its rows.
struct Figures {
    used: usize,
    total: usize,
    unit: &'static str,
}

impl Figures {
    fn cell(&self, theme: &Theme, used: i64, total: i64, bar: usize) -> Cell {
        let shown = format!("{total}{}", self.unit);
        let mut cell = vec![
            piece(
                format!("{used:>0$}", self.used),
                Theme::load(float(used), float(total)),
            ),
            piece(format!("/{shown:<0$}", self.total), Role::Muted),
        ];
        if bar > 0 {
            cell.push((" ".to_owned(), Style::Plain));
            cell.extend(theme.bar(used, total, bar, None));
        }
        cell
    }
}

struct Table<'a> {
    theme: &'a Theme,
    model: &'a Model,
    lines: Vec<Line<'a>>,
    detail: bool,
    cpu: Figures,
    memory: Figures,
    gres: Figures,
}

impl Table<'_> {
    /// Who and state, then Slurm's TRES order: nodes, CPUs, memory, GPUs, and what is free: on a
    /// cluster with GPUs, those a new job may take and the CPUs a new job without GPUs may.
    fn grid(&self, bar: usize) -> Grid<'_> {
        let gres = self.model.gres.to_uppercase();
        let mut columns = vec![
            Column::left("NAME").capped(NAME_MAX),
            Column::left("STATE").capped(STATE_MAX),
        ];
        columns.extend([
            Column::right("IDLE"),
            Column::right("OFF"),
            Column::left("CPU"),
            Column::left("MEMORY"),
        ]);
        let mut groups = Vec::new();
        if self.model.has_gres {
            columns.extend([
                Column::left(&gres),
                Column::right(&gres),
                Column::right("CPU"),
            ]);
            groups.push(Group {
                label: "FREE".to_owned(),
                first: columns.len() - 2,
                last: columns.len() - 1,
            });
        } else {
            columns.push(Column::right("FREE"));
        }
        let mut grid = Grid::new(self.theme, columns)
            .grouped(groups)
            .sparing(&["OFF", "IDLE", "MEMORY", "STATE"].map(Spare::Column));
        for line in &self.lines {
            let Some((prefix, row)) = line else {
                grid.rule();
                continue;
            };
            let state = if self.detail { &row.state } else { row.class };
            let mut cells = vec![
                vec![(row.name.clone(), name_style(row, prefix))],
                vec![piece(state, state_role(row.class))],
                counted(row.pool.map(|pool| pool.idle), Role::Ok),
                counted(row.pool.map(|pool| pool.off), Role::Hot),
                self.cpu.cell(self.theme, row.used.cpu, row.total.cpu, bar),
                self.memory
                    .cell(self.theme, gib(row.used.mem), gib(row.total.mem), bar),
            ];
            if self.model.has_gres {
                cells.push(
                    self.gres
                        .cell(self.theme, row.used.gres, row.total.gres, bar),
                );
                cells.push(counted(Some(row.free_gres), Role::Ok));
            }
            cells.push(counted(Some(row.free_cpu), Role::Ok));
            grid.framed_row(
                cells,
                Frame {
                    prefix: prefix.clone(),
                    ..framed(self.theme, row.mine)
                },
            );
        }
        grid
    }
}

pub(crate) fn show(theme: &Theme, model: &Model, asked: Asked) -> String {
    if model.nodes.is_empty() {
        let nothing = "No node data (run on a Slurm client with scontrol access).";
        return theme.note(&[piece(nothing, Role::Warn)], 2, 2) + "\n";
    }
    if asked.layout == Layout::Gpus {
        return crate::gpus::show(theme, model, asked.detail);
    }
    let nodes = model.node_rows();
    let lines = lines(theme, model, &nodes, asked);
    let rows: Vec<&Row> = lines.iter().flatten().map(|(_, row)| *row).collect();
    let table = Table {
        cpu: Figures {
            used: widest(&rows, |row| row.used.cpu),
            total: widest(&rows, |row| row.total.cpu),
            unit: "",
        },
        memory: Figures {
            used: widest(&rows, |row| gib(row.used.mem)),
            total: widest(&rows, |row| gib(row.total.mem)) + 1,
            unit: "G",
        },
        gres: Figures {
            used: widest(&rows, |row| row.used.gres),
            total: widest(&rows, |row| row.total.gres),
            unit: "",
        },
        theme,
        model,
        lines,
        detail: asked.detail,
    };
    let bars = if model.has_gres { 3 } else { 2 };
    let room = theme
        .cols
        .saturating_sub(table.grid(0).total())
        .div_euclid(bars)
        .saturating_sub(1);
    let bar = if room.min(BAR) >= BAR_MIN {
        room.min(BAR)
    } else {
        0
    };
    let nodes = number(&model.nodes);
    let mut tally = vec![piece(
        format!("{nodes} node{}", if nodes == 1 { "" } else { "s" }),
        Role::Sub,
    )];
    if let Some(cluster) = model.pools.cluster.pool {
        if cluster.off != 0 {
            tally.push(piece(format!("{} off", cluster.off), Role::Hot));
        }
        tally.push(piece(format!("{}% in use", occupied(cluster)), Role::Sub));
    }
    let mut out = String::new();
    if model.gres_pinned && !model.has_gres {
        let said = format!(
            "no node advertises gres/{}; FREE counts CPUs alone.",
            model.gres
        );
        out = format!("  {}\n\n", theme.paint(Role::Warn, &said));
    }
    out + &table.grid(bar).render("Resources", &tally) + "\n"
}

/// Said when Slurm hides jobs (`PrivateData`): every allocated core and GRES belongs to some job,
/// so when the visible ones hold far less, the figures counted from jobs are partial.
pub(crate) fn privacy_note(theme: &Theme, model: &Model) -> Option<String> {
    let cluster = &model.pools.cluster;
    let mut short = Vec::new();
    if model.has_gres && cluster.used.gres != 0 && 100 * model.held.gres < 95 * cluster.used.gres {
        short.push(format!(
            "{} of {} allocated {}",
            model.held.gres, cluster.used.gres, model.gres
        ));
    }
    if cluster.used.cpu != 0 && 100 * model.held.cpu < 95 * cluster.used.cpu {
        short.push(format!(
            "{} of {} allocated cpu",
            model.held.cpu, cluster.used.cpu
        ));
    }
    if short.is_empty() {
        return None;
    }
    let first = format!(
        "! only {} belong to jobs you can see (PrivateData);",
        short.join(" and ")
    );
    let second =
        "USERS, WHY and shared pools (counted from jobs) are partial; node figures are not.";
    Some(format!(
        "  {}\n    {}\n\n",
        theme.paint(Role::Hot, &first),
        theme.paint(Role::Hot, second)
    ))
}
