//! Why jobs wait, as a tree: family, then Slurm's code, then the partition and user behind it.

use std::cmp::Reverse;

use ct_slurm::states::{REASON_TITLE, word};
use ct_term::grid::{Cell, Column, Frame, Grid, Spare};
use ct_term::palette::Role;
use ct_term::theme::{Piece, Style, Theme, piece};
use indexmap::IndexMap;

use crate::draw::framed;
use crate::model::{Asked, Model, Waiting};

/// The narrowest column of Slurm's own words worth showing.
const WORDS_MIN: usize = 12;

/// How a family of reasons is drawn.
pub(crate) fn family_role(family: &str) -> Role {
    match family {
        "wait" => Role::Warn,
        "limit" => Role::Hot,
        "over" | "error" => Role::Crit,
        "nodes" => Role::Info,
        "start" => Role::Done,
        "held" => Role::Muted,
        _ => Role::Sub,
    }
}

fn sum<'a>(rows: impl IntoIterator<Item = &'a Waiting>) -> Asked {
    rows.into_iter().fold(Asked::default(), |sum, row| Asked {
        jobs: sum.jobs + row.asked.jobs,
        nodes: sum.nodes + row.asked.nodes,
        cpu: sum.cpu + row.asked.cpu,
        gres: sum.gres + row.asked.gres,
    })
}

/// The rows by a key, those who ask for most first.
fn heaviest<'a>(
    rows: &[&'a Waiting],
    key: impl Fn(&Waiting) -> String,
) -> Vec<(String, Asked, Vec<&'a Waiting>)> {
    let mut groups: IndexMap<String, Vec<&Waiting>> = IndexMap::new();
    for row in rows {
        groups.entry(key(row)).or_default().push(row);
    }
    let mut groups: Vec<_> = groups
        .into_iter()
        .map(|(name, rows)| (name, sum(rows.iter().copied()), rows))
        .collect();
    groups.sort_by_cached_key(|(name, asked, _)| {
        (Reverse((asked.gres, asked.nodes, asked.jobs)), name.clone())
    });
    groups
}

struct Table<'a> {
    theme: &'a Theme,
    model: &'a Model,
    detail: bool,
    /// The columns Slurm's own words have, 0 for none.
    words: usize,
}

impl Table<'_> {
    fn row(
        &self,
        label: Piece,
        prefix: String,
        asked: Asked,
        style: Style,
        user: Option<Piece>,
        note: &str,
    ) -> (Vec<Cell>, Frame) {
        let own = user
            .as_ref()
            .is_some_and(|(user, _)| !user.is_empty() && *user == self.model.me);
        let mut cells = vec![vec![label]];
        cells.extend(self.detail.then(|| vec![user.unwrap_or_default()]));
        let gres = self.model.has_gres.then_some(asked.gres);
        let figures = [asked.jobs, asked.nodes, asked.cpu].into_iter().chain(gres);
        cells.extend(figures.map(|n| {
            vec![(
                n.to_string(),
                if n == 0 { Role::Faint.into() } else { style },
            )]
        }));
        cells.extend((self.words > 0).then(|| vec![piece(note, Role::Faint)]));
        (
            cells,
            Frame {
                prefix,
                ..framed(self.theme, own)
            },
        )
    }

    fn grid(&self) -> Grid<'_> {
        let mut columns = vec![Column::left("REASON").capped(34)];
        columns.extend(self.detail.then(|| Column::left("USER").capped(16)));
        columns.extend(["JOBS", "NODES", "CPU"].map(Column::right));
        columns.extend(
            self.model
                .has_gres
                .then(|| Column::right(self.model.gres.to_uppercase())),
        );
        columns.extend((self.words > 0).then(|| Column::left("DETAIL").capped(self.words)));
        let mut grid =
            Grid::new(self.theme, columns).sparing(&[Spare::Column("NODES"), Spare::Column("CPU")]);
        let glyphs = self.theme.glyphs;
        let mut add = |(cells, frame): (Vec<Cell>, Frame)| grid.framed_row(cells, frame);
        let all: Vec<&Waiting> = self.model.waiting.iter().collect();
        for (family, asked, rows) in heaviest(&all, |row| row.family.to_owned()) {
            let role = family_role(&family);
            let title = word(REASON_TITLE, &family).unwrap_or_default();
            add(self.row(
                (title.to_owned(), Style::Bold(role)),
                String::new(),
                asked,
                Style::Bold(Role::Text),
                None,
                "",
            ));
            let codes = heaviest(&rows, |row| row.code.clone());
            for (i, (code, asked, rows)) in codes.iter().enumerate() {
                let last = i + 1 == codes.len();
                let note = self
                    .model
                    .reason_details
                    .get(code)
                    .map_or("", String::as_str);
                let branch = if last { glyphs.end } else { glyphs.tee };
                add(self.row(
                    piece(code, role),
                    branch.to_owned(),
                    *asked,
                    Role::Text.into(),
                    None,
                    note,
                ));
                if !self.detail {
                    continue;
                }
                let leaves = heaviest(rows, |row| format!("{}\0{}", row.partition, row.user));
                for (k, (_, asked, rows)) in leaves.iter().enumerate() {
                    let Some(leaf) = rows.first() else { continue };
                    let trunk = if last { glyphs.gap } else { glyphs.pipe };
                    let branch = if k + 1 == leaves.len() {
                        glyphs.end
                    } else {
                        glyphs.tee
                    };
                    let style = if leaf.user == self.model.me {
                        Style::Bold(Role::Own)
                    } else {
                        Role::Text.into()
                    };
                    let user = Some((leaf.user.clone(), style));
                    let label = piece(&leaf.partition, Role::Sub);
                    add(self.row(
                        label,
                        format!("{trunk}{branch}"),
                        *asked,
                        Role::Sub.into(),
                        user,
                        "",
                    ));
                }
            }
        }
        let total = self.row(
            ("total".to_owned(), Style::Bold(Role::Sub)),
            String::new(),
            sum(all),
            Style::Bold(Role::Sub),
            None,
            "",
        );
        grid.rule();
        grid.framed_row(total.0, total.1);
        grid
    }
}

/// Nothing is written between the rows, so the tree and the figures stay unbroken; what a
/// family means is in `sq --help`.
pub(crate) fn show(theme: &Theme, model: &Model, detail: bool) -> String {
    if model.waiting.is_empty() {
        return theme.section("Why", 40, &[piece("nothing pending", Role::Faint)]) + "\n";
    }
    let mut table = Table {
        theme,
        model,
        detail,
        words: 0,
    };
    // Slurm's own words take what the window has left, and only when Slurm gave some.
    if model
        .waiting
        .iter()
        .any(|row| model.reason_details.contains_key(&row.code))
    {
        let left = theme.cols.saturating_sub(table.grid().total() + 1);
        table.words = if left >= WORDS_MIN { left } else { 0 };
    }
    let sums = sum(&model.waiting);
    let mut tally = vec![piece(
        format!(
            "{} job{} waiting",
            sums.jobs,
            if sums.jobs == 1 { "" } else { "s" }
        ),
        Role::Warn,
    )];
    if model.has_gres && sums.gres != 0 {
        tally.push(piece(
            format!("{} {} requested", sums.gres, model.gres),
            Role::Sub,
        ));
    }
    table.grid().render("Why", &tally) + "\n"
}
