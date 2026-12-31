//! Each GPU of each node: who holds it, and what it does now.

use ct_prom::live::Figures;
use ct_slurm::states::OUTSIDE_SLURM;
use ct_term::grid::{Cell, Column, Grid, Spare};
use ct_term::measure::{Clock, duration, size};
use ct_term::palette::Role;
use ct_term::theme::{NONE, Style, Theme, piece};
use ct_text::number::{round, truncate};

use crate::draw::{framed, plural};
use crate::model::{Gpu, Model, Use};
use crate::resources::{BAR_MIN, NAME_MAX};

/// The widest its bars get.
const BAR: usize = 6;
/// The columns kept for the processes outside Slurm before the bars.
const OUTSIDE_ROOM: usize = 24;
// A GPU is hot so many degrees below the temperature its clocks slow down at, crit so many;
// one that does not report that temperature counts from the fallback.
const HOT: f64 = 15.0;
const CRIT: f64 = 5.0;
const FALLBACK: f64 = 90.0;

fn state_role(state: Use) -> Role {
    match state {
        Use::Free => Role::Ok,
        Use::Used => Role::Sub,
        Use::Off => Role::Hot,
        Use::Outside => Role::Warn,
    }
}

/// The people with a process on a GPU outside any job, largest first, once each.
fn outside_users(live: Option<&Figures>) -> Vec<&str> {
    let mut users = Vec::new();
    for process in live.map(|live| live.outside.as_slice()).unwrap_or_default() {
        if !process.user.is_empty() && !users.contains(&process.user.as_str()) {
            users.push(&process.user);
        }
    }
    users
}

fn temperature_role(temperature: Option<f64>, slowdown: Option<f64>) -> Role {
    let Some(temperature) = temperature else {
        return Role::Faint;
    };
    let margin = slowdown
        .filter(|&slowdown| slowdown != 0.0)
        .unwrap_or(FALLBACK)
        - temperature;
    if margin <= CRIT {
        Role::Crit
    } else if margin <= HOT {
        Role::Hot
    } else {
        Role::Sub
    }
}

/// UTIL, MEM, TEMP, POWER and the processes outside of one GPU, with bars of so many columns.
/// Each process's user is named where USER does not already say it alone.
fn live_cells(theme: &Theme, live: &Figures, bar: usize, named: bool) -> [Cell; 5] {
    let space = || (" ".to_owned(), Style::Plain);
    let percent = live.busy.map(|busy| round(100.0 * busy));
    let role = match percent {
        None | Some(0) => Role::Faint,
        Some(50..) => Role::Ok,
        Some(_) => Role::Sub,
    };
    let shown = percent.map_or_else(|| NONE.to_owned(), |percent| format!("{percent}%"));
    let mut util = vec![piece(&shown, role)];
    if bar > 0 {
        util = vec![piece(format!("{shown:>4}"), role), space()];
        util.extend(theme.bar(
            percent.unwrap_or(0),
            if percent.is_some() { 100 } else { 0 },
            bar,
            Some(role.into()),
        ));
    }
    let capacity = live.capacity.filter(|&capacity| capacity != 0.0);
    let used = live.memory.map_or_else(|| NONE.to_owned(), size);
    let mut memory = vec![match capacity {
        Some(capacity) => piece(
            format!("{used}/{}", size(capacity)),
            Theme::load(live.memory.unwrap_or(0.0), capacity),
        ),
        None => piece(used, Role::Sub),
    }];
    if bar > 0 {
        memory.push(space());
        memory.extend(theme.bar(
            truncate(live.memory.unwrap_or(0.0)),
            truncate(capacity.unwrap_or(0.0)),
            bar,
            None,
        ));
    }
    let degree = if theme.ascii { "C" } else { "\u{b0}C" };
    let process = |process: &ct_prom::live::Process| {
        let user = if named {
            format!("{} ", process.user)
        } else {
            String::new()
        };
        ct_text::text::strip(&format!("{user}{} {}", process.name, size(process.bytes))).to_owned()
    };
    let outside: Vec<String> = live.outside.iter().map(process).collect();
    let figure = |value: Option<f64>, unit: &str| {
        value.map_or_else(|| NONE.to_owned(), |value| format!("{value:.0}{unit}"))
    };
    let outside_role = if outside.is_empty() {
        Role::Text
    } else {
        Role::Warn
    };
    [
        util,
        memory,
        vec![piece(
            figure(live.temperature, degree),
            temperature_role(live.temperature, live.slowdown),
        )],
        vec![piece(figure(live.power, "W"), Role::Muted)],
        vec![piece(outside.join(", "), outside_role)],
    ]
}

fn watts(total: f64) -> String {
    if total >= 1000.0 {
        format!("{:.1} kW", total / 1000.0)
    } else {
        format!("{total:.0} W")
    }
}

struct Table<'a> {
    theme: &'a Theme,
    model: &'a Model,
    rows: Vec<&'a Gpu>,
    detail: bool,
    live: bool,
}

impl Table<'_> {
    fn grid(&self, bar: usize) -> Grid<'_> {
        let mut columns = vec![
            Column::left("NODE").capped(NAME_MAX),
            Column::right(self.model.gres.to_uppercase()),
        ];
        columns.extend(["TYPE", "STATE", "USER", "JOB"].map(Column::left));
        columns.push(Column::right("TIME"));
        if self.live {
            columns.extend([
                Column::left("UTIL"),
                Column::left("MEM"),
                Column::right("TEMP"),
                Column::right("POWER"),
            ]);
            columns.push(Column::left(OUTSIDE_SLURM.to_uppercase()).wrapping());
        }
        let mut grid = Grid::new(self.theme, columns)
            .sparing(&["POWER", "TEMP", "TYPE", "TIME", "MEM", "JOB"].map(Spare::Column));
        let mut last = None;
        for gpu in &self.rows {
            if last.is_some_and(|last| last != gpu.node) {
                grid.rule();
            }
            let Some(node) = self.model.nodes.get(gpu.node) else {
                continue;
            };
            let state = match gpu.state {
                Use::Off if self.detail => &node.state,
                Use::Off => node.class,
                other => other.word(),
            };
            let live = gpu.live.as_ref().filter(|_| self.live);
            let outside = outside_users(live);
            let named = |plain: Role, bold: Role| {
                if gpu.mine {
                    Style::Bold(bold)
                } else {
                    plain.into()
                }
            };
            let who = if !gpu.user.is_empty() {
                (gpu.user.clone(), named(Role::Text, Role::Node))
            } else if !outside.is_empty() {
                (outside.join(","), named(Role::Warn, Role::Warn))
            } else {
                piece(if gpu.state == Use::Used { "?" } else { "" }, Role::Text)
            };
            let time = if gpu.elapsed == 0 {
                String::new()
            } else {
                duration(gpu.elapsed, Clock::Short)
            };
            let mut cells: Vec<Cell> = [
                piece(
                    if last == Some(gpu.node) {
                        ""
                    } else {
                        &node.name
                    },
                    Role::Node,
                ),
                piece(gpu.index.to_string(), Role::Sub),
                piece(
                    if gpu.kind.is_empty() { NONE } else { &gpu.kind },
                    Role::Sub,
                ),
                piece(state, state_role(gpu.state)),
                who,
                piece(&gpu.job, Role::Sub),
                piece(time, Role::Muted),
            ]
            .map(|cell| vec![cell])
            .into();
            if let Some(live) = live {
                cells.extend(live_cells(
                    self.theme,
                    live,
                    bar,
                    !gpu.user.is_empty() || outside.len() > 1,
                ));
            }
            grid.framed_row(cells, framed(self.theme, gpu.mine));
            last = Some(gpu.node);
        }
        grid
    }

    /// The widest bars the window has room for, 0 for none.
    fn bar(&self) -> usize {
        if !self.live {
            return 0;
        }
        let grid = self.grid(0);
        let outside = grid.widths().last().copied().unwrap_or(0);
        let room =
            (self.theme.cols + outside).saturating_sub(grid.total() + outside.min(OUTSIDE_ROOM));
        let bar = BAR.min(room.div_euclid(2).saturating_sub(1));
        if bar >= BAR_MIN { bar } else { 0 }
    }
}

/// USER names who uses a GPU no job holds, the last column each process and its memory.
pub(crate) fn show(theme: &Theme, model: &Model, detail: bool) -> String {
    let shown = |gpu: &&Gpu| {
        model
            .nodes
            .get(gpu.node)
            .is_some_and(|node| model.filters.takes_node(&node.name, &node.partitions))
    };
    let rows: Vec<&Gpu> = model.gpus.iter().filter(shown).collect();
    if rows.is_empty() {
        return theme.note(
            &[piece(
                format!("No node here has a {}.", model.gres),
                Role::Faint,
            )],
            2,
            2,
        ) + "\n";
    }
    let live = matches!(model.live_read, Some(Ok(())));
    let mut nodes: Vec<usize> = rows.iter().map(|gpu| gpu.node).collect();
    nodes.dedup();
    let of = |state: Use| rows.iter().filter(|gpu| gpu.state == state).count();
    let free = of(Use::Free);
    let mut tally = vec![
        piece(
            format!("{} node{}", nodes.len(), plural(nodes.len())),
            Role::Sub,
        ),
        piece(format!("{} {}s", rows.len(), model.gres), Role::Sub),
        piece(
            format!("{free} free"),
            if free > 0 { Role::Ok } else { Role::Faint },
        ),
    ];
    if of(Use::Outside) > 0 {
        tally.push(piece(
            format!("{} {OUTSIDE_SLURM}", of(Use::Outside)),
            Role::Warn,
        ));
    }
    if live {
        let figures = |gpu: &&&Gpu| gpu.live.is_some();
        let in_use = rows
            .iter()
            .filter(figures)
            .filter(|gpu| matches!(gpu.state, Use::Used | Use::Outside));
        let busy: Vec<f64> = in_use.filter_map(|gpu| gpu.live.as_ref()?.busy).collect();
        if !busy.is_empty() {
            let mean = 100.0 * busy.iter().sum::<f64>()
                / ct_text::number::float(crate::model::count(busy.len()));
            tally.push(piece(format!("in use {}% busy", round(mean)), Role::Sub));
        }
        let power: Vec<f64> = rows
            .iter()
            .filter_map(|gpu| gpu.live.as_ref()?.power)
            .collect();
        if !power.is_empty() {
            tally.push(piece(watts(power.iter().sum()), Role::Muted));
        }
    }
    if let Some(Err(why)) = &model.live_read {
        tally.push(piece(format!("no live figures: {why}"), Role::Faint));
    }
    let table = Table {
        theme,
        model,
        rows,
        detail,
        live,
    };
    table.grid(table.bar()).render("Resources", &tally) + "\n"
}
