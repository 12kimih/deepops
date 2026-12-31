//! The job list.

use std::cmp::Ordering;

use ct_slurm::jobs::array_task_ids;
use ct_slurm::states::{rank, reason_family};
use ct_sys::time;
use ct_term::grid::{Column, Grid, Spare};
use ct_term::measure::{Clock, duration};
use ct_term::palette::Role;
use ct_term::theme::{NONE, Piece, Style, Theme, piece};
use indexmap::IndexMap;

use crate::draw::{framed, plural};
use crate::model::{Job, Model};
use crate::quota::team_cell;
use crate::reasons::family_role;

/// A column the list can go by.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum SortKey {
    Id,
    Name,
    User,
    State,
    Partition,
    Qos,
    Nodes,
    Cpu,
    Gres,
    Time,
    Limit,
    Priority,
    Start,
}

/// The names of the columns --sort takes, in the order its help has them.
pub(crate) const SORT: [(&str, SortKey); 13] = [
    ("id", SortKey::Id),
    ("name", SortKey::Name),
    ("user", SortKey::User),
    ("state", SortKey::State),
    ("partition", SortKey::Partition),
    ("qos", SortKey::Qos),
    ("nodes", SortKey::Nodes),
    ("cpu", SortKey::Cpu),
    ("gres", SortKey::Gres),
    ("time", SortKey::Time),
    ("limit", SortKey::Limit),
    ("prio", SortKey::Priority),
    ("start", SortKey::Start),
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Sort {
    pub(crate) key: SortKey,
    pub(crate) largest_first: bool,
}

impl SortKey {
    fn compare(self, a: &Job, b: &Job) -> Ordering {
        // No limit, and no start worked out yet, come after every figure.
        let limit = |job: &Job| {
            if job.limit_unlimited {
                i64::MAX
            } else {
                job.limit_minutes.unwrap_or(0)
            }
        };
        let start = |job: &Job| {
            if job.expected_start == 0 {
                i64::MAX
            } else {
                job.expected_start
            }
        };
        match self {
            SortKey::Id => a.id.cmp(&b.id),
            SortKey::Name => a.name.cmp(&b.name),
            SortKey::User => a.user.cmp(&b.user),
            SortKey::State => rank(&a.state).cmp(&rank(&b.state)),
            SortKey::Partition => a.partition().cmp(&b.partition()),
            SortKey::Qos => a.qos.cmp(&b.qos),
            SortKey::Nodes => a.node_count.cmp(&b.node_count),
            SortKey::Cpu => a.cpus.cmp(&b.cpus),
            SortKey::Gres => a.gres_count.cmp(&b.gres_count),
            SortKey::Time => a.elapsed.cmp(&b.elapsed),
            SortKey::Limit => limit(a).cmp(&limit(b)),
            SortKey::Priority => a.priority.cmp(&b.priority),
            SortKey::Start => start(a).cmp(&start(b)),
        }
    }
}

/// Which jobs the list has, and how.
#[derive(Debug, Clone, Default)]
pub(crate) struct List {
    /// Only the reader's own, unless a job filter chose others.
    pub(crate) only_mine: bool,
    /// Pending jobs above running ones.
    pub(crate) group: bool,
    /// Slurm's words beside a pending reason.
    pub(crate) detail: bool,
    /// The waiting jobs alone, by when Slurm expects them to start.
    pub(crate) start: bool,
    pub(crate) sort: Vec<Sort>,
    /// Each waiting task of an array on a line of its own.
    pub(crate) tasks: bool,
    /// Each job's team, where the cluster has teams.
    pub(crate) teams: bool,
}

/// A line of the list: a job, or one waiting task of its array.
#[derive(Debug, Clone, Copy)]
struct Line<'a> {
    job: &'a Job,
    task: Option<i64>,
}

/// The jobs with each record of an array's waiting tasks as one line a task. A list Slurm cut
/// short keeps its record: its tasks are not all named.
fn tasks_apart(lines: Vec<Line<'_>>) -> Vec<Line<'_>> {
    let mut out = Vec::new();
    for line in lines {
        let ids = array_task_ids(&line.job.task_spec);
        if ids.is_empty() {
            out.push(line);
            continue;
        }
        out.extend(ids.into_iter().map(|id| Line {
            task: Some(id),
            ..line
        }));
    }
    out
}

fn sorted<'a>(mut lines: Vec<Line<'a>>, group: bool, sort: &[Sort]) -> Vec<Line<'a>> {
    // Grouped, they stay as the model has them.
    if sort.is_empty() && !group {
        lines.sort_by_key(|line| line.job.id);
    }
    // Each sort keeps the order of equals, so the first column has the last word.
    for by in sort.iter().rev() {
        lines.sort_by(|a, b| {
            if by.largest_first {
                by.key.compare(b.job, a.job)
            } else {
                by.key.compare(a.job, b.job)
            }
        });
    }
    if group {
        lines.sort_by_key(|line| rank(&line.job.state));
    }
    lines
}

/// How a job's state is drawn: its role, and its mark in each set of glyphs.
fn state_style(code: &str) -> (Role, &'static str, &'static str) {
    match code {
        "R" => (Role::Ok, "*", "●"),
        "PD" => (Role::Warn, "o", "○"),
        "CG" => (Role::Info, "~", "◐"),
        "CD" => (Role::Done, "+", "✓"),
        "S" | "ST" | "PR" => (Role::Hot, "=", "◼"),
        "F" | "NF" | "CA" | "TO" | "BF" | "DL" | "OOM" => (Role::Crit, "x", "✕"),
        _ => (Role::Sub, ".", "◇"),
    }
}

fn state_word(code: &str) -> &str {
    match code {
        "R" => "running",
        "PD" => "pending",
        "CG" => "completing",
        "CD" => "completed",
        "S" => "suspended",
        other => other,
    }
}

/// What a narrow terminal goes without, the least telling first; names are cut short before.
const SPARE: [&str; 8] = [
    "N",
    "LIMIT",
    "PRIO",
    "TEAM",
    "QOS",
    "NAME",
    "CPU",
    "PARTITION",
];

/// The one column order, as in every table: who, state, where, resources in Slurm's TRES order,
/// then time and priority. A clipped job ID says nothing true, so it never narrows. `counted`: the
/// header of the GPUs' count, where their partition says their type.
fn columns(start: bool, counted: Option<String>) -> [Column; 14] {
    [
        Column::right("JOBID").capped(20),
        Column::left("NAME").capped(20).clipped(10),
        Column::left("USER").capped(12).clipped(8),
        Column::left("TEAM").capped(10),
        Column::left("ST").capped(4),
        Column::left("PARTITION").capped(12),
        Column::left("QOS").capped(12),
        Column::right("N").capped(3),
        Column::right("CPU").capped(11),
        match counted {
            Some(gres) => Column::right(gres).capped(3),
            None => Column::left("GRES").capped(16),
        },
        Column::left("NODE(REASON)").capped(22).clipped(14),
        if start {
            Column::right("START").capped(16)
        } else {
            Column::right("TIME").capped(10)
        },
        Column::right("LIMIT").capped(10),
        Column::right("PRIO").capped(11),
    ]
}

fn cells(
    theme: &Theme,
    &Line { job, task }: &Line<'_>,
    list: &List,
    counted: bool,
) -> [String; 14] {
    let or_none = |text: &str| {
        if text.is_empty() {
            NONE.to_owned()
        } else {
            text.to_owned()
        }
    };
    let place = if !job.pending() {
        job.nodes.clone()
    } else if list.detail && !job.reason_detail.is_empty() {
        format!("({}: {})", job.reason, job.reason_detail)
    } else {
        format!("({})", job.reason)
    };
    let when = match (list.start, job.expected_start) {
        (true, 0) => NONE.to_owned(),
        (true, start) => time::minute(time::local(start)),
        (false, _) if job.holds && job.elapsed != 0 => duration(job.elapsed, Clock::Short),
        (false, _) => NONE.to_owned(),
    };
    let limit = job.limit_minutes.filter(|&minutes| minutes != 0);
    let limit = match limit.and_then(|minutes| minutes.checked_mul(60)) {
        _ if job.limit_unlimited => theme.glyphs.infinite.to_owned(),
        Some(seconds) => duration(seconds, Clock::Short),
        None => NONE.to_owned(),
    };
    let (_, ascii, mark) = state_style(&job.state);
    [
        task.map_or_else(|| job.label.clone(), |id| job.task_label(id)),
        job.name.clone(),
        job.user.clone(),
        or_none(&job.teams.join(",")),
        format!("{} {}", if theme.ascii { ascii } else { mark }, job.state),
        or_none(&job.partition()),
        or_none(&job.qos),
        job.node_count.to_string(),
        if job.cpus == job.cpus_most {
            job.cpus.to_string()
        } else {
            format!("{}-{}", job.cpus, job.cpus_most)
        },
        if counted && job.gres_count == 0 {
            NONE.to_owned()
        } else if counted {
            job.gres_count.to_string()
        } else {
            or_none(&job.gres)
        },
        place,
        when,
        limit,
        job.priority.to_string(),
    ]
}

/// A job and the cells of its line.
type Drawn<'a> = (&'a Job, [String; 14]);

/// The job list. The sections below it summarise everyone's jobs, whatever it shows.
pub(crate) fn show(theme: &Theme, model: &Model, list: &List) -> String {
    let only_mine = list.only_mine && !model.filters.narrow();
    let mut lines: Vec<Line<'_>> = model
        .jobs
        .iter()
        .filter(|job| !only_mine || job.user == model.me)
        .map(|job| Line { job, task: None })
        .collect();
    let mut sort = list.sort.clone();
    if list.start {
        lines.retain(|line| line.job.pending());
        if sort.is_empty() {
            sort = vec![
                Sort {
                    key: SortKey::Start,
                    largest_first: false,
                },
                Sort {
                    key: SortKey::Priority,
                    largest_first: true,
                },
            ];
        }
    }
    if list.tasks {
        lines = tasks_apart(lines);
    }
    let lines = sorted(lines, list.group, &sort);
    if lines.is_empty() {
        let nobody = if only_mine {
            "none of yours"
        } else {
            "queue empty"
        };
        return theme.section("Jobs", 40, &[piece(nobody, Role::Faint)]) + "\n";
    }

    let names = &model.teams.names;
    let of_partition = |job: &Job| {
        let mut kind = job.gres.split(':').skip(1).collect::<Vec<_>>();
        kind.pop();
        kind.is_empty() || kind == [job.partition().as_str()]
    };
    let counted = model.has_gres && lines.iter().all(|line| of_partition(line.job));
    let columns = columns(list.start, counted.then(|| model.gres.to_uppercase()));
    let mut rows: Vec<Drawn<'_>> = Vec::with_capacity(lines.len());
    for line in lines {
        rows.push((line.job, cells(theme, &line, list, counted)));
    }
    let with_teams = list.teams && !names.is_empty();
    let shown = |column: &Column| with_teams || column.header != "TEAM";
    let heads: Vec<String> = columns.iter().map(|column| column.header.clone()).collect();
    let mut grid = Grid::new(
        theme,
        columns
            .iter()
            .filter(|column| shown(column))
            .cloned()
            .collect(),
    )
    .sparing(&SPARE.map(Spare::Column));

    let mut counts: IndexMap<&str, usize> = IndexMap::new();
    let mut mine = 0;
    let mut before = None;
    for (job, cells) in &rows {
        let rank_ = rank(&job.state);
        if list.group && before != Some(rank_) {
            let (label, role) = match rank_ {
                0 => ("PENDING", Role::Warn),
                1 => ("RUNNING", Role::Ok),
                _ => ("OTHER", Role::Sub),
            };
            let alike = rows
                .iter()
                .filter(|(job, _)| rank(&job.state) == rank_)
                .count();
            grid.divider(&format!("{label} ({alike})"), role);
        }
        before = Some(rank_);
        *counts.entry(&job.state).or_insert(0) += 1;
        let own = job.user == model.me;
        mine += usize::from(own);
        let styled = heads.iter().zip(cells).filter_map(|(header, cell)| {
            if header == "TEAM" {
                return with_teams.then(|| team_cell(names, &job.teams));
            }
            let style = cell_style(job, header, cell, own);
            Some(vec![(cell.clone(), style)])
        });
        grid.framed_row(styled.collect(), framed(theme, own));
    }
    grid.render(
        "Jobs",
        &tally(&rows, &counts, list.group, (!only_mine).then_some(mine)),
    ) + "\n"
}

/// One tone a row from two facts: whose job it is, and whether it has started.
fn cell_style(job: &Job, header: &str, cell: &str, own: bool) -> Style {
    let step = usize::from(!own) + usize::from(job.pending());
    let (base, dim) = (Theme::tone(step), Theme::tone(step + 1));
    let role = match header {
        _ if cell == NONE => Role::Faint,
        "ST" => state_style(&job.state).0,
        "NAME" if own => return Style::Bold(base),
        "USER" if own => Role::Own,
        "NODE(REASON)" if job.pending() => family_role(reason_family(&job.reason)),
        "NAME" | "USER" | "NODE(REASON)" | "JOBID" | "TIME" | "START" => base,
        _ => dim,
    };
    role.into()
}

fn tally(
    rows: &[Drawn<'_>],
    counts: &IndexMap<&str, usize>,
    group: bool,
    mine: Option<usize>,
) -> Vec<Piece> {
    let mut tally = if group {
        vec![piece(
            format!("{} job{}", rows.len(), plural(rows.len())),
            Role::Sub,
        )]
    } else {
        counts
            .iter()
            .map(|(code, n)| piece(format!("{n} {}", state_word(code)), state_style(code).0))
            .collect()
    };
    tally.extend(
        mine.filter(|&mine| mine > 0)
            .map(|mine| piece(format!("{mine} yours"), Role::Own)),
    );
    tally
}
