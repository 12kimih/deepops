//! The table of the `QoS`, and the lines under it on what a person may hold and run.

use ct_queue::quota::{self, ANY, Quota, type_label};
use ct_term::grid::{Cell, Column, Frame, Grid, Spare};
use ct_term::measure::{Clock, duration};
use ct_term::palette::Role;
use ct_term::theme::{NONE, Piece, Style, Theme, piece};
use ct_text::Json;
use ct_text::text::rstrip;
use indexmap::IndexMap;

use super::limits::in_order;
use super::model::{Jobs, Model, Row, Tres};

const NAME_MOST: usize = 20;

/// The table of the `QoS`: a line for each kind of job, or for each time their partitions allow,
/// where a `QoS` differs in it; what holds for the whole `QoS` on its first line.
fn table<'t>(theme: &'t Theme, model: &Model) -> Grid<'t> {
    let rows = &model.rows;
    let mut lines = rows.iter().flat_map(|row| &row.times);
    let told = |row: &Row| row.times.len() == 1 || row.times.iter().all(|time| time.jobs.is_some());
    let kinds = lines.any(|time| time.jobs.is_some()) && rows.iter().all(told);
    let partitions =
        !kinds && (model.partitions_shown || rows.iter().any(|row| row.times.len() > 1));
    // Without the use, the limits alone, where there are any.
    let cpus = model.usage || rows.iter().any(|row| row.held.cpu.limit.is_some());
    let limited = |at: &usize| {
        let mut quotas = rows.iter().filter_map(|row| row.held.gpu.get(*at));
        model.usage || quotas.any(|(_, quota)| quota.limit.is_some())
    };
    let gpus: Vec<usize> = (0..model.gpu_types.len()).filter(limited).collect();
    let running = rows.iter().any(|row| row.held.jobs.limited());
    // Each column there is, and what a line says in it: the row, its time, and whether it is the
    // row's first line.
    let mut columns = vec![Column::left("NAME").capped(NAME_MOST)];
    columns.extend(kinds.then(|| Column::left("JOBS")));
    columns.extend(partitions.then(|| Column::left("PARTITIONS").wrapping()));
    columns.push(Column::right("MAX WALL"));
    columns.extend(running.then(|| Column::right("RUNNING")));
    columns.extend(cpus.then(|| Column::right("CPU")));
    let heads = gpus.iter().filter_map(|&at| model.gpu_types.get(at));
    columns
        .extend(heads.map(|kind| Column::right(type_label(if kind == ANY { "" } else { kind }))));
    columns.extend([
        Column::left("PREEMPTS").wrapping(),
        Column::left("PREEMPTED BY").wrapping(),
        Column::right("PRIORITY"),
    ]);
    let exempt = rows.iter().any(|row| row.exempt_seconds.is_some());
    let grace = rows.iter().any(|row| row.grace_seconds.is_some());
    columns.extend(exempt.then(|| Column::right("EXEMPT")));
    columns.extend(grace.then(|| Column::right("GRACE")));
    let spare = ["GRACE", "EXEMPT", "PRIORITY", "PREEMPTED BY"].map(Spare::Column);
    let mut grid = Grid::new(theme, columns).sparing(&spare);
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
        let span = |seconds: Option<i64>| {
            plain(seconds.map_or_else(String::new, |seconds| duration(seconds, Clock::Full)))
        };
        let name = if row.mine {
            Style::Bold(base)
        } else {
            Style::In(base)
        };
        for (i, time) in row.times.iter().enumerate() {
            let first = |cell: Cell| if i == 0 { cell } else { Vec::new() };
            let mut cells: Vec<Cell> = vec![first(vec![(row.name.clone(), name)])];
            cells.extend(kinds.then(|| {
                let kind = time.jobs.map_or("any", |jobs| jobs.name());
                plain(kind.to_owned())
            }));
            cells.extend(partitions.then(|| plain(time.partitions.join(","))));
            cells.push(span(time.seconds));
            // What a kind of job holds stands in its own line.
            let here = |other: Jobs| time.jobs.map_or(i == 0, |jobs| jobs != other);
            let held = |quota: &Quota, here: bool| {
                if here {
                    quota.cell(theme, 0, 0)
                } else {
                    Cell::new()
                }
            };
            let own = time.jobs.is_some() || i == 0;
            cells.extend(running.then(|| held(row.held.jobs.of(time.jobs), own)));
            cells.extend(cpus.then(|| held(&row.held.cpu, here(Jobs::Gpu))));
            let quotas = gpus.iter().filter_map(|&at| row.held.gpu.get(at));
            cells.extend(quotas.map(|(_, quota)| held(quota, here(Jobs::Cpu))));
            cells.push(plain(time.preempts.join(",")));
            cells.push(plain(time.preempted_by.join(",")));
            cells.push(first(plain(row.priority.to_string())));
            cells.extend(exempt.then(|| first(span(row.exempt_seconds))));
            cells.extend(grace.then(|| first(span(row.grace_seconds))));
            let mark = (row.mine && i == 0).then(|| piece(theme.glyphs.own, Role::Own));
            grid.framed_row(
                cells,
                Frame {
                    mark,
                    ..Frame::default()
                },
            );
        }
    }
    grid
}

/// Whose use the figures of the table are, for its title.
fn whose(model: &Model) -> String {
    let who = &model.user;
    let shown = |qos: &str| model.rows.iter().any(|row| row.name == qos);
    let quotas = model.teams.rows.iter();
    let quotas: Vec<_> = quotas
        .filter(|quota| model.teams_mine.contains(&quota.team) && shown(&quota.qos))
        .collect();
    if quotas.is_empty() {
        return format!("in use by {who}");
    }
    let names = model.rows.iter().map(|row| &row.name);
    let shared: Vec<_> = names
        .filter(|name| quotas.iter().any(|quota| quota.qos == **name))
        .collect();
    let teams = model.teams_mine.iter();
    let teams: Vec<_> = teams
        .filter(|team| quotas.iter().any(|quota| quota.team == **team))
        .collect();
    let s = if teams.len() > 1 { "s" } else { "" };
    let (shared, teams) = (together(&shared), together(&teams));
    format!("in use by {who}, GPUs on {shared} by team{s} {teams}")
}

pub(super) fn show(theme: &Theme, model: &Model) -> String {
    if model.rows.is_empty() {
        let none = format!("{} may not submit against any QoS.", model.user);
        return theme.note(&[piece(none, Role::Warn)], 2, 2) + "\n";
    }
    let of = model.usage.then(|| piece(whose(model), Role::Sub));
    let mut tally: Vec<Piece> = of.into_iter().collect();
    if model.hidden > 0 {
        tally.push(piece(
            format!("{} hidden (--all)", model.hidden),
            Role::Faint,
        ));
    }
    let mut out = vec![table(theme, model).render("QoS", &tally), String::new()];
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

/// The limits that no column and no line of its own says: of the licenses those not told of stand as
/// Slurm names them, so no limit goes unsaid.
fn per_person<'t>(tres: &'t Tres, model: &Model) -> Vec<(&'t str, &'t Json)> {
    let mut items = in_order(tres, &model.order);
    items.retain(|(key, _)| !model.licenses_told.iter().any(|told| told == key));
    items
}

/// The lines under the table: the limits a person has on the partitions with a `QoS` of their
/// own, on the jobs several `QoS` count together, in each `QoS`, and the caps on their jobs in each account.
fn facts(model: &Model) -> Vec<[Piece; 2]> {
    let line = |head: String, text: String| [piece(head, Role::Part), piece(text, Role::Sub)];
    let mut lines = Vec::new();
    for (name, own) in &model.partition_qos {
        let limits = per_person(&own.per_user, model);
        if !limits.is_empty() {
            lines.push(line(
                format!("On {} (their QoS {name}): ", together(&own.partitions)),
                format!("at most {} per person.", tres_words(&limits, 1)),
            ));
        }
    }
    for one in &model.counted {
        let shared = if one.qos.len() > 1 {
            ", counted together"
        } else {
            ""
        };
        lines.push(line(
            format!("{}: ", together(&one.qos)),
            format!("{}{shared}.", jobs(one.limit, "running GPU")),
        ));
    }
    for row in &model.rows {
        let limits = per_person(&row.per_user, model);
        let mut parts = Vec::new();
        if !limits.is_empty() {
            let words = tres_words(&limits, row.threads);
            parts.push(format!("at most {words} per person"));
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
