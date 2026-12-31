//! A table whose widths follow the plain text, so colour never disturbs alignment.
//!
//! Free text has no place between rows: it breaks the tree lines and the columns a reader
//! follows. Explanations belong in a column, a heading's tally, or the command's --help.

mod records;

use std::borrow::Cow;
use std::collections::HashMap;

use crate::measure::{balanced, indented, longest_word, truncated, width};
use crate::palette::Role;
use crate::theme::{Piece, Style, Theme};

/// A wrapping column narrows to no fewer columns than this.
const WRAP_MIN: usize = 8;
/// A longer word does not hold its column wide.
const WORD_MAX: usize = 20;
/// Rows that wrap to more lines than this on average read better as records.
const TALL: usize = 3;

/// A cell: one piece, or several of different styles (a figure and its bar).
pub type Cell = Vec<Piece>;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Align {
    #[default]
    Left,
    Right,
}

#[derive(Debug, Clone, Default)]
pub struct Column {
    pub header: String,
    pub align: Align,
    /// The most columns a cell of one piece takes; 0 for no limit.
    pub cap: usize,
    /// Free text that may narrow and run on over more lines.
    pub wrap: bool,
    /// Text that may be cut short, to no fewer columns than this.
    pub clip: Option<usize>,
}

impl Column {
    pub fn left(header: impl Into<String>) -> Self {
        Column {
            header: header.into(),
            ..Column::default()
        }
    }

    pub fn right(header: impl Into<String>) -> Self {
        Column {
            align: Align::Right,
            ..Column::left(header)
        }
    }

    #[must_use]
    pub fn capped(self, cap: usize) -> Self {
        Column { cap, ..self }
    }

    #[must_use]
    pub fn wrapping(self) -> Self {
        Column { wrap: true, ..self }
    }

    #[must_use]
    pub fn clipped(self, least: usize) -> Self {
        Column {
            clip: Some(least),
            ..self
        }
    }

    /// The header in so many columns: a clipped one's without its parentheses where they have no
    /// room (NODE(REASON), NODE).
    fn heading(&self, cols: usize) -> Cow<'_, str> {
        if width(&self.header) <= cols {
            return Cow::Borrowed(&self.header);
        }
        truncated(self.header.split('(').next().unwrap_or_default(), cols)
    }
}

/// A label over a run of columns that share a meaning (── A10 ── over its HIGH and LOW).
#[derive(Debug, Clone)]
pub struct Group {
    pub label: String,
    pub first: usize,
    pub last: usize,
}

/// What a table goes without where it has no room.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Spare {
    /// Every column of this header.
    Column(&'static str),
    Tail,
}

/// What stands around a row's cells.
#[derive(Debug, Clone, Default)]
pub struct Frame {
    /// A mark of one column before the row.
    pub mark: Option<Piece>,
    /// Tree glyphs before the first cell.
    pub prefix: String,
    /// A text drawn already, after the last cell.
    pub tail: String,
}

#[derive(Debug, Clone)]
enum Line {
    Row(Vec<Cell>, Frame),
    Rule,
    Divider(String, Role),
}

#[derive(Debug, Clone)]
pub struct Grid<'t> {
    theme: &'t Theme,
    columns: Vec<Column>,
    groups: Vec<Group>,
    /// The header and width of the tail.
    tail: Option<(String, usize)>,
    /// What goes where there is no room, the least telling first.
    spare: Vec<Spare>,
    lines: Vec<Line>,
}

/// How tall a table is: the lines its rows take; how unevenly, the sum of their squares; the
/// lines of the cells themselves.
type Height = (usize, usize, usize);
/// The lines each row's cell of a column takes at a width.
type Stacks = HashMap<(usize, usize), Vec<usize>>;

fn cell_width(cell: &Cell) -> usize {
    cell.iter().map(|(text, _)| width(text)).sum()
}

fn cell_text(cell: &Cell) -> String {
    cell.iter().map(|(text, _)| text.as_str()).collect()
}

fn padded(text: &str, cols: usize, align: Align) -> String {
    let gap = " ".repeat(cols.saturating_sub(width(text)));
    if align == Align::Right {
        gap + text
    } else {
        text.to_owned() + &gap
    }
}

fn trimmed(mut line: String) -> String {
    line.truncate(ct_text::text::rstrip(&line).len());
    line
}

impl<'t> Grid<'t> {
    pub fn new(theme: &'t Theme, columns: Vec<Column>) -> Self {
        Grid {
            theme,
            columns,
            groups: Vec::new(),
            tail: None,
            spare: Vec::new(),
            lines: Vec::new(),
        }
    }

    /// What the table goes without where it has no room, one after another: a wider terminal only
    /// ever adds columns.
    #[must_use]
    pub fn sparing(mut self, spare: &[Spare]) -> Self {
        self.spare = spare.to_vec();
        self
    }

    #[must_use]
    pub fn grouped(mut self, groups: Vec<Group>) -> Self {
        self.groups = groups;
        self
    }

    #[must_use]
    pub fn tailed(mut self, header: &str, cols: usize) -> Self {
        self.tail = Some((header.to_owned(), cols));
        self
    }

    pub fn row(&mut self, cells: Vec<Cell>) {
        self.framed_row(cells, Frame::default());
    }

    pub fn framed_row(&mut self, mut cells: Vec<Cell>, frame: Frame) {
        cells.resize_with(self.columns.len(), || vec![(String::new(), Style::Plain)]);
        for (cell, column) in cells.iter_mut().zip(&self.columns) {
            if let [(text, _)] = cell.as_mut_slice()
                && column.cap > 0
            {
                *text = truncated(text, column.cap).into_owned();
            }
        }
        self.lines.push(Line::Row(cells, frame));
    }

    pub fn rule(&mut self) {
        self.lines.push(Line::Rule);
    }

    /// A rule with a label in it, heading a group of rows: ── LABEL ─────.
    pub fn divider(&mut self, label: &str, role: Role) {
        self.lines.push(Line::Divider(label.to_owned(), role));
    }

    fn rows(&self) -> impl Iterator<Item = (&Vec<Cell>, &Frame)> {
        self.lines.iter().filter_map(|line| match line {
            Line::Row(cells, frame) => Some((cells, frame)),
            Line::Rule | Line::Divider(..) => None,
        })
    }

    /// The lines under the headers' rule, each boundary with one: the divider where a rule
    /// meets one, one rule where two meet.
    fn ruled(&self) -> Vec<&Line> {
        let all: Vec<&Line> = std::iter::once(&Line::Rule).chain(&self.lines).collect();
        let doubled = |i: usize| matches!(all.get(i + 1), Some(Line::Rule | Line::Divider(..)));
        all.iter()
            .enumerate()
            .filter(|&(i, line)| !(matches!(line, Line::Rule) && doubled(i)))
            .map(|(_, line)| *line)
            .collect()
    }

    /// The columns before a row's first cell that its prefix takes.
    fn lead(column: usize, frame: &Frame) -> usize {
        if column == 0 { width(&frame.prefix) } else { 0 }
    }

    /// The width of each column at the widest cell it holds.
    pub fn widths(&self) -> Vec<usize> {
        let mut widths: Vec<usize> = self
            .columns
            .iter()
            .map(|column| width(&column.header))
            .collect();
        for (cells, frame) in self.rows() {
            for (c, (cell, widest)) in cells.iter().zip(&mut widths).enumerate() {
                *widest = (*widest).max(cell_width(cell) + Self::lead(c, frame));
            }
        }
        for group in &self.groups {
            let Some(members) = widths.get_mut(group.first..=group.last) else {
                continue;
            };
            // A rule and a space on each side of the label; short of it the columns widen in
            // turn, so they stay even.
            let need = width(&group.label) + 4;
            let span = members.iter().sum::<usize>() + members.len().saturating_sub(1);
            for i in 0..need.saturating_sub(span) {
                let at = i.checked_rem(members.len()).unwrap_or(0);
                if let Some(member) = members.get_mut(at) {
                    *member += 1;
                }
            }
        }
        widths
    }

    fn total_of(&self, widths: &[usize]) -> usize {
        let tail = self.tail.as_ref().map_or(0, |(_, cols)| 1 + cols);
        2 + widths.len().saturating_sub(1) + widths.iter().sum::<usize>() + tail
    }

    /// Columns the table takes at its natural width, its margin and tail included.
    pub fn total(&self) -> usize {
        self.total_of(&self.widths())
    }

    /// The narrowest a wrapping column goes.
    fn floor(&self, column: usize, natural: usize) -> usize {
        let texts = self
            .rows()
            .filter_map(|(cells, _)| cells.get(column))
            .flatten();
        let word = texts.map(|(text, _)| longest_word(text)).max();
        let word = word.unwrap_or(0).min(WORD_MAX);
        let header = self
            .columns
            .get(column)
            .map_or(0, |column| width(&column.header));
        natural.min(header.max(WRAP_MIN).max(word))
    }

    fn wrapping(&self) -> Vec<usize> {
        self.columns
            .iter()
            .enumerate()
            .filter(|(_, column)| column.wrap)
            .map(|(c, _)| c)
            .collect()
    }

    /// This table without some of what it can spare.
    fn without(&self, gone: &[Spare]) -> Self {
        let kept: Vec<usize> = self
            .columns
            .iter()
            .enumerate()
            .filter(|(_, column)| {
                let named =
                    |spare: &Spare| matches!(spare, Spare::Column(name) if *name == column.header);
                !gone.iter().any(named)
            })
            .map(|(c, _)| c)
            .collect();
        let tail = !gone.contains(&Spare::Tail);
        let place = |c: usize| kept.iter().position(|&kept| kept == c);
        let groups = self.groups.iter().filter_map(|group| {
            let mut on = (group.first..=group.last).filter_map(place);
            let first = on.next()?;
            Some(Group {
                label: group.label.clone(),
                first,
                last: on.next_back().unwrap_or(first),
            })
        });
        let lines = self.lines.iter().map(|line| match line {
            Line::Row(cells, frame) => {
                let cells = kept.iter().filter_map(|&c| cells.get(c)).cloned();
                let mut frame = frame.clone();
                if !tail {
                    frame.tail.clear();
                }
                Line::Row(cells.collect(), frame)
            }
            other => other.clone(),
        });
        Grid {
            theme: self.theme,
            columns: kept
                .iter()
                .filter_map(|&c| self.columns.get(c))
                .cloned()
                .collect(),
            groups: groups.collect(),
            tail: self.tail.clone().filter(|_| tail),
            spare: Vec::new(),
            lines: lines.collect(),
        }
    }

    /// The table with as many of its columns as fit, and their widths; None where none does.
    fn fit(&self) -> Option<(Cow<'_, Self>, Vec<usize>)> {
        let rows = self.rows().count();
        for n in 0..=self.spare.len() + 1 {
            let mut grid = Cow::Borrowed(self);
            if let Some(gone) = self.spare.get(..n.min(self.spare.len())).filter(|_| n > 0) {
                let mut less = self.without(gone);
                if n > self.spare.len() {
                    // None is left to go without.
                    for column in &mut less.columns {
                        column.clip = column.clip.map(|least| least.min(WRAP_MIN));
                    }
                }
                grid = Cow::Owned(less);
            }
            let Some(widths) = grid.fitted() else {
                continue;
            };
            let at = |c: usize| (c, widths.get(c).copied().unwrap_or(0));
            let wrapping: Vec<(usize, usize)> = grid.wrapping().into_iter().map(at).collect();
            if grid.height(&wrapping, &mut Stacks::new()).0 <= TALL * rows {
                return Some((grid, widths));
            }
        }
        None
    }

    /// The widths that fit the theme's, the clipped columns narrowed, then the wrapping ones; None
    /// where even their narrowest do not fit.
    fn fitted(&self) -> Option<Vec<usize>> {
        let mut widths = self.widths();
        let mut over = self.total_of(&widths).saturating_sub(self.theme.cols);
        for (column, cols) in self.columns.iter().zip(&mut widths) {
            let Some(least) = column.clip else { continue };
            let off = over.min(cols.saturating_sub(least));
            *cols -= off;
            over -= off;
        }
        if over == 0 {
            return Some(widths);
        }
        let at = |widths: &[usize], c: usize| widths.get(c).copied().unwrap_or(0);
        // Each wrapping column: which, its least, its most and what it has now.
        let mut wrapping: Vec<[usize; 4]> = self
            .wrapping()
            .into_iter()
            .map(|c| {
                let natural = at(&widths, c);
                [c, self.floor(c, natural), natural, natural]
            })
            .collect();
        let spare = |[_, least, _, now]: &[usize; 4]| now - least;
        if over > wrapping.iter().map(spare).sum() {
            return None;
        }
        for _ in 0..over {
            // What is over, off the column with the most room to give, the first of those.
            let most = wrapping
                .iter_mut()
                .rev()
                .max_by_key(|column| spare(column))?;
            most[3] -= 1;
        }
        self.even_out(&mut wrapping);
        for [c, _, _, now] in wrapping {
            *widths.get_mut(c)? = now;
        }
        Some(widths)
    }

    /// Room goes from one wrapping column to another as long as it makes the rows shorter.
    fn even_out(&self, columns: &mut [[usize; 4]]) {
        let mut seen = Stacks::new();
        let widths = |columns: &[[usize; 4]]| -> Vec<(usize, usize)> {
            columns.iter().map(|&[c, _, _, now]| (c, now)).collect()
        };
        let mut best = self.height(&widths(columns), &mut seen);
        loop {
            let mut found: Option<(Height, usize, usize, usize)> = None;
            for (from, &[_, least, _, has]) in columns.iter().enumerate() {
                for (to, &[_, _, natural, now]) in columns.iter().enumerate() {
                    if from == to {
                        continue;
                    }
                    for n in 1..=(has - least).min(natural - now) {
                        let mut moved = widths(columns);
                        for (i, (_, cols)) in moved.iter_mut().enumerate() {
                            if i == from {
                                *cols -= n;
                            } else if i == to {
                                *cols += n;
                            }
                        }
                        let height = self.height(&moved, &mut seen);
                        let one = (height, n, from, to);
                        if found.is_none_or(|found| one < found) {
                            found = Some(one);
                        }
                    }
                }
            }
            let Some((height, n, from, to)) = found.filter(|found| found.0 < best) else {
                return;
            };
            best = height;
            for (i, column) in columns.iter_mut().enumerate() {
                if i == from {
                    column[3] -= n;
                } else if i == to {
                    column[3] += n;
                }
            }
        }
    }

    /// A cell as the lines it takes: a wrapping column's text over as many as it needs, any
    /// other cell on one, a clipped column's cut to the room.
    fn stacked(&self, column: usize, cell: &Cell, room: usize) -> Vec<Cell> {
        match cell.as_slice() {
            [(text, style)] if self.columns.get(column).is_some_and(|c| c.clip.is_some()) => {
                vec![vec![(truncated(text, room).into_owned(), *style)]]
            }
            [(text, style)]
                if self.columns.get(column).is_some_and(|c| c.wrap) && width(text) > room =>
            {
                // A row under another keeps its indent.
                let (indent, body) = indented(text);
                let under = " ".repeat(indent);
                let lines = balanced(body, room.saturating_sub(indent).max(1));
                lines
                    .into_iter()
                    .map(|line| vec![(format!("{under}{line}"), *style)])
                    .collect()
            }
            _ => vec![cell.clone()],
        }
    }

    /// The lines each row's cell of a column takes at a width.
    fn stack(&self, column: usize, cols: usize) -> Vec<usize> {
        self.rows()
            .filter_map(|(cells, frame)| {
                let room = cols.saturating_sub(Self::lead(column, frame));
                Some(self.stacked(column, cells.get(column)?, room).len())
            })
            .collect()
    }

    /// How tall the rows are with the wrapping columns at these widths.
    fn height(&self, widths: &[(usize, usize)], seen: &mut Stacks) -> Height {
        let mut rows: Vec<usize> = Vec::new();
        let mut cells = 0;
        for &(c, cols) in widths {
            let stack = seen.entry((c, cols)).or_insert_with(|| self.stack(c, cols));
            rows.resize(stack.len(), 0);
            for (row, &lines) in rows.iter_mut().zip(stack.iter()) {
                *row = (*row).max(lines);
                cells += lines;
            }
        }
        (
            rows.iter().sum(),
            rows.iter().map(|lines| lines * lines).sum(),
            cells,
        )
    }

    /// The table under its heading, no newline at its end; with the columns it has room for, as
    /// records where it has too little for any.
    pub fn render(&self, title: &str, tally: &[Piece]) -> String {
        match self.fit() {
            Some((grid, widths)) => grid.table(title, tally, &widths),
            None => self.records(title, tally),
        }
    }

    fn table(&self, title: &str, tally: &[Piece], widths: &[usize]) -> String {
        let theme = self.theme;
        // A narrow table still leaves its heading's title and tally apart; past the width the
        // tally goes under the title, and the rules span what is drawn.
        let plain = tally.iter().map(|(text, _)| width(text)).sum::<usize>()
            + 3 * tally.len().saturating_sub(1);
        let title_width = 2 + width(theme.glyphs.section) + width(title);
        let mut heading = title_width + 3 + plain;
        if heading > theme.cols {
            heading = title_width.max((title_width - width(title) + plain).min(theme.cols));
        }
        let total = self.total_of(widths).max(heading);

        let mut out = vec![theme.section(title, total, tally)];
        if !self.groups.is_empty() {
            out.push(self.group_line(widths));
        }
        let headers = self
            .columns
            .iter()
            .zip(widths)
            .map(|(column, &cols)| padded(&column.heading(cols), cols, column.align));
        let mut head = format!("  {}", headers.collect::<Vec<_>>().join(" "));
        if let Some((header, _)) = self.tail.as_ref().filter(|(header, _)| !header.is_empty()) {
            head = format!("{head} {header}");
        }
        out.push(theme.paint(Role::Head, &trimmed(head)));
        for line in self.ruled() {
            match line {
                Line::Rule => out.push(theme.rule(total)),
                Line::Divider(label, role) => out.push(self.divided(label, *role, total)),
                Line::Row(cells, frame) => self.draw(&mut out, cells, frame, widths),
            }
        }
        out.join("\n")
    }

    fn mark(&self, frame: &Frame) -> String {
        let painted = frame
            .mark
            .as_ref()
            .map(|(text, style)| self.theme.paint(*style, text));
        painted
            .filter(|mark| !mark.is_empty())
            .unwrap_or_else(|| " ".to_owned())
    }

    fn draw(&self, out: &mut Vec<String>, cells: &[Cell], frame: &Frame, widths: &[usize]) {
        let rooms: Vec<usize> = widths
            .iter()
            .enumerate()
            .map(|(c, cols)| cols.saturating_sub(Self::lead(c, frame)))
            .collect();
        let stacks: Vec<Vec<Cell>> = cells
            .iter()
            .zip(&rooms)
            .enumerate()
            .map(|(c, (cell, &room))| self.stacked(c, cell, room))
            .collect();
        for i in 0..stacks.iter().map(Vec::len).max().unwrap_or(0) {
            let mut line = if i == 0 {
                self.mark(frame)
            } else {
                " ".to_owned()
            };
            line.push(' ');
            line.push_str(&self.prefix(frame, i));
            for ((stack, column), &room) in stacks.iter().zip(&self.columns).zip(&rooms) {
                let nothing = Vec::new();
                let cell = stack.get(i).unwrap_or(&nothing);
                let gap = " ".repeat(room.saturating_sub(cell_width(cell)));
                let body = self.theme.painted(cell);
                match column.align {
                    Align::Right => line.extend([gap.as_str(), &body, " "]),
                    Align::Left => line.extend([body.as_str(), &gap, " "]),
                }
            }
            out.push(if i == 0 && !frame.tail.is_empty() {
                line + &frame.tail
            } else {
                trimmed(line)
            });
        }
    }

    /// The tree before a row's first line, blanks as wide before the lines it runs on to.
    fn prefix(&self, frame: &Frame, line: usize) -> String {
        if line == 0 {
            self.theme.paint(Role::Rule, &frame.prefix)
        } else {
            " ".repeat(width(&frame.prefix))
        }
    }

    fn divided(&self, label: &str, role: Role, total: usize) -> String {
        let (theme, rule) = (self.theme, self.theme.glyphs.rule);
        let rest = rule.repeat(total.saturating_sub(width(label) + 6));
        format!(
            "  {} {} {}",
            theme.paint(Role::Rule, &rule.repeat(2)),
            theme.paint(role, label),
            theme.paint(Role::Rule, &rest)
        )
    }

    /// The labels of the groups over their columns, blank elsewhere.
    fn group_line(&self, widths: &[usize]) -> String {
        let rule = self.theme.glyphs.rule;
        let mut parts = Vec::new();
        let mut c = 0;
        while let Some(&cols) = widths.get(c) {
            let Some(group) = self.groups.iter().rfind(|group| group.first == c) else {
                parts.push(" ".repeat(cols));
                c += 1;
                continue;
            };
            let members = widths.get(group.first..=group.last).unwrap_or_default();
            let inner = format!(" {} ", group.label);
            let free = (members.iter().sum::<usize>() + members.len().saturating_sub(1))
                .saturating_sub(width(&inner));
            let left = free.div_euclid(2);
            let side = |cols: usize| self.theme.paint(Role::Rule, &rule.repeat(cols));
            parts.push(format!(
                "{}{}{}",
                side(left),
                self.theme.paint(Role::Head, &inner),
                side(free - left)
            ));
            c = group.last + 1;
        }
        trimmed(format!("  {}", parts.join(" ")))
    }
}
