//! The table of the `QoS`, and the lines under it on what a person may hold and run.

use ct_queue::quota::{self, ANY};
use ct_slurm::order::SiteOrder;
use ct_term::grid::{Cell, Column, Frame, Grid};
use ct_term::measure::{Clock, duration, width};
use ct_term::palette::Role;
use ct_term::theme::{NONE, Piece, Style, Theme, piece};
use ct_text::Json;
use ct_text::text::rstrip;
use indexmap::IndexMap;

use super::limits::in_order;
use super::model::{Model, Tres};

/// The width of a quota's bar; it shrinks to fit, to no less than the least, then goes.
const BAR: usize = 6;
const BAR_LEAST: usize = 3;
const NAME_MOST: usize = 20;

fn table<'t>(theme: &'t Theme, model: &Model, bar: usize) -> Grid<'t> {
    let rows = &model.rows;
    let exempt = rows.iter().any(|row| row.exempt_seconds.is_some());
    let grace = rows.iter().any(|row| row.grace_seconds.is_some());
    // Where the time differs by partition, each line says whose it is.
    let partitions = model.partitions_shown || rows.iter().any(|row| row.times.len() > 1);
    let mut columns = vec![Column::left("NAME").capped(NAME_MOST)];
    if partitions {
        columns.push(Column::left("PARTITIONS").wrapping());
    }
    columns.extend([
        Column::right("PRIORITY"),
        Column::left("PREEMPTS").wrapping(),
        Column::left("PREEMPTED BY").wrapping(),
    ]);
    columns.extend(model.gpu_types.iter().map(Column::left));
    columns.push(Column::left("MAX WALL"));
    columns.extend(exempt.then(|| Column::right("EXEMPT")));
    columns.extend(grace.then(|| Column::right("GRACE")));
    let mut grid = Grid::new(theme, columns);
    let figure = |at: usize| {
        let figures = rows.iter().filter_map(|row| row.gpu.get(at));
        figures
            .map(|(_, quota)| width(&quota.figure()))
            .max()
            .unwrap_or(0)
    };
    let figures: Vec<usize> = (0..model.gpu_types.len()).map(figure).collect();
    for row in rows {
        let base = if row.mine { Role::Text } else { Role::Sub };
        // Absence is not a value.
        let plain = |text: String| -> Cell {
            if text.is_empty() || text == NONE {
                vec![piece(NONE, Role::Faint)]
            } else {
                vec![piece(text, base)]
            }
        };
        let time = |seconds: Option<i64>| {
            plain(seconds.map_or_else(String::new, |seconds| duration(seconds, Clock::Full)))
        };
        let name = if row.mine {
            Style::Bold(base)
        } else {
            Style::In(base)
        };
        let mut cells: Vec<Cell> = vec![vec![(row.name.clone(), name)]];
        let Some((first, others)) = row.times.split_first() else {
            continue;
        };
        if partitions {
            cells.push(plain(first.partitions.join(",")));
        }
        cells.push(plain(row.priority.to_string()));
        cells.push(plain(first.preempts.join(",")));
        cells.push(plain(first.preempted_by.join(",")));
        let quotas = row.gpu.iter().zip(&figures);
        cells.extend(quotas.map(|((_, quota), &wide)| quota.cell(theme, bar, wide)));
        let at = cells.len();
        cells.push(time(first.seconds));
        if exempt {
            cells.push(time(row.exempt_seconds));
        }
        if grace {
            cells.push(time(row.grace_seconds));
        }
        let mark = row.mine.then(|| piece(theme.glyphs.own, Role::Own));
        grid.framed_row(
            cells,
            Frame {
                mark,
                ..Frame::default()
            },
        );
        for longest in others {
            let mut cells = vec![Vec::new(), plain(longest.partitions.join(","))];
            cells.push(Vec::new());
            cells.push(plain(longest.preempts.join(",")));
            cells.push(plain(longest.preempted_by.join(",")));
            cells.resize(at, Vec::new());
            cells.push(time(longest.seconds));
            grid.row(cells);
        }
    }
    grid
}

pub(super) fn show(theme: &Theme, model: &Model, only_mine: bool) -> String {
    if model.rows.is_empty() {
        let none = format!("{} may not submit against any QoS.", model.user);
        return theme.note(&[piece(none, Role::Warn)], 2, 2) + "\n";
    }
    // The bars go first, for they repeat the figures; then the columns of names wrap, so that
    // no name is cut.
    let mut bar = if model.gpu_types.is_empty() { 0 } else { BAR };
    let mut grid = table(theme, model, bar);
    while grid.total() > theme.cols && bar > 0 {
        bar = if bar > BAR_LEAST { bar - 1 } else { 0 };
        grid = table(theme, model, bar);
    }
    let mine = model.rows.iter().filter(|row| row.mine).count();
    let mut tally = vec![piece(format!("{} QoS", model.rows.len()), Role::Sub)];
    if mine > 0 && !only_mine {
        tally.push(piece(format!("{mine} yours"), Role::Own));
    }
    if model.hidden > 0 {
        tally.push(piece(
            format!("{} hidden (--all)", model.hidden),
            Role::Faint,
        ));
    }
    let mut out = vec![grid.render("QoS", &tally), String::new()];
    let teams: Vec<_> = model.teams.rows.iter().collect();
    let (names, columns) = (&model.teams.names, &model.teams.columns);
    out.extend(quota::show(
        theme,
        names,
        &teams,
        columns,
        &model.teams_mine,
    ));
    out.extend(facts(model).iter().map(|line| theme.note(line, 2, 4)));
    if let Some(error) = &model.usage_error {
        let said = format!("live usage unavailable: {error}");
        out.push(theme.note(&[piece(said, Role::Crit)], 2, 2));
    }
    rstrip(&out.join("\n")).to_owned() + "\n\n"
}

/// An s after the noun of a count that is not one.
fn plural(n: i64) -> &'static str {
    if n == 1 { "" } else { "s" }
}

/// A person's limits in words: 256 CPUs (128 cores), 2 h100 GPUs, 512G memory.
fn tres_words(tres: &[(&str, &Json)], threads: i64) -> String {
    let words = |&(key, n): &(&str, &Json)| {
        let Some(n) = n.as_int() else {
            return format!("{key}={}", n.repr());
        };
        let s = plural(n);
        let gpus = match key.strip_prefix("gres/gpu") {
            Some("") => Some(String::new()),
            Some(kind) => kind.strip_prefix(':').map(|kind| {
                if kind == ANY {
                    String::new()
                } else {
                    format!("{kind} ")
                }
            }),
            None => None,
        };
        match (key, gpus) {
            ("cpu", _) if threads > 1 && n.rem_euclid(threads) == 0 => {
                format!("{n} CPU{s} ({} cores)", n.div_euclid(threads))
            }
            ("cpu", _) => format!("{n} CPU{s}"),
            ("mem", _) if n.rem_euclid(1024) == 0 => format!("{}G memory", n.div_euclid(1024)),
            ("mem", _) => format!("{n}M memory"),
            ("node", _) => format!("{n} node{s}"),
            (_, Some(kind)) => format!("{n} {kind}GPU{s}"),
            _ => format!("{key}={n}"),
        }
    };
    tres.iter().map(words).collect::<Vec<_>>().join(", ")
}

fn jobs(n: i64, kind: &str) -> String {
    format!("at most {n} {kind} job{} per person", plural(n))
}

/// The names as a sentence has them: "a, b and c".
fn together(names: &[impl AsRef<str>]) -> String {
    let names: Vec<&str> = names.iter().map(AsRef::as_ref).collect();
    match names.split_last() {
        Some((last, [])) => (*last).to_owned(),
        Some((last, others)) => format!("{} and {last}", others.join(", ")),
        None => String::new(),
    }
}

/// The limits a person reads. A license is how the site holds a `QoS` to some jobs at a time, not
/// something a job asks for; but `cpus`, the limit on one that counts CPUs, is so many CPUs.
fn per_person<'t>(
    tres: &'t Tres,
    order: &SiteOrder,
    cpus: Option<&'t Json>,
) -> Vec<(&'t str, &'t Json)> {
    let mut items = in_order(tres, order);
    items.retain(|(key, _)| !key.starts_with("license/"));
    if let Some(cpus) = cpus.filter(|_| !tres.contains_key("cpu")) {
        let kind = |key: &str| key.split(':').next().unwrap_or(key) < "cpu";
        items.insert(items.partition_point(|&(key, _)| kind(key)), ("cpu", cpus));
    }
    items
}

/// The lines under the table: the limits a person has on the partitions with a `QoS` of their
/// own, in each `QoS`, and the caps on their jobs in each account.
fn facts(model: &Model) -> Vec<[Piece; 2]> {
    let line = |head: String, text: String| [piece(head, Role::Part), piece(text, Role::Sub)];
    let mut lines = Vec::new();
    for (name, own) in &model.partition_qos {
        let limits = per_person(&own.per_user, &model.order, None);
        if !limits.is_empty() {
            lines.push(line(
                format!("On {} (their QoS {name}): ", together(&own.partitions)),
                format!("at most {} per person.", tres_words(&limits, 1)),
            ));
        }
    }
    for row in &model.rows {
        let cpus = model.cpu_key.as_ref().and_then(|key| row.per_user.get(key));
        let limits = per_person(&row.per_user, &model.order, cpus);
        let mut parts = Vec::new();
        if !limits.is_empty() {
            let words = tres_words(&limits, row.threads);
            let alone = if cpus.is_some() {
                " in jobs without GPUs"
            } else {
                ""
            };
            parts.push(format!("at most {words}{alone} per person"));
        }
        parts.extend(row.running_jobs.map(|n| jobs(n, "running")));
        parts.extend(row.submitted_jobs.map(|n| jobs(n, "queued")));
        if !parts.is_empty() {
            lines.push(line(format!("{}: ", row.name), parts.join(", ") + "."));
        }
    }
    let mut caps: IndexMap<String, Vec<&str>> = IndexMap::new();
    for account in &model.accounts {
        let now = account.running.map(|n| format!(" ({n} running)"));
        let running = account.running_limit.map(|n| jobs(n, "running"));
        let running = running.map(|text| text + &now.unwrap_or_default());
        let queued = account.submit_limit.map(|n| jobs(n, "queued"));
        let parts: Vec<String> = running.into_iter().chain(queued).collect();
        let accounts = caps.entry(parts.join(", ")).or_default();
        accounts.push(&account.name);
    }
    for (text, accounts) in &caps {
        let (s, each) = if accounts.len() > 1 {
            ("s", ", each")
        } else {
            ("", "")
        };
        lines.push(line(
            format!("Account{s} {}: ", together(accounts)),
            format!("{text}{each}."),
        ));
    }
    lines
}
