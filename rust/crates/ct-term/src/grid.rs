//! A table whose widths follow the plain text, so colour never disturbs alignment.
//!
//! Free text has no place between rows: it breaks the tree lines and the columns a reader
//! follows. Explanations belong in a column, a heading's tally, or the command's --help.

use crate::measure::{balanced, indented, truncated, width, wrap};
use crate::palette::Role;
use crate::theme::{Piece, Style, Theme};

/// A wrapping column narrows to no fewer columns than this.
const WRAP_MIN: usize = 8;
/// A longer word does not hold its column wide.
const WORD_MAX: usize = 20;
/// Rows that wrap to more lines than this on average read better as records.
const TALL: usize = 2;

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
}

/// A label over a run of columns that share a meaning (── A10 ── over its HIGH and LOW).
#[derive(Debug, Clone)]
pub struct Group {
    pub label: String,
    pub first: usize,
    pub last: usize,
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
    lines: Vec<Line>,
}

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
            lines: Vec::new(),
        }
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
        let words = texts
            .flat_map(|(text, _)| text.split([' ', ',', '/']))
            .map(width);
        let word = words.max().unwrap_or(0).min(WORD_MAX);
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

    /// The widths that fit the theme's, the wrapping columns narrowed; None where even their
    /// narrowest do not fit.
    fn fitted(&self) -> Option<Vec<usize>> {
        let mut widths = self.widths();
        let at = |widths: &[usize], c: usize| widths.get(c).copied().unwrap_or(0);
        let floors: Vec<(usize, usize)> = self
            .wrapping()
            .into_iter()
            .map(|c| (c, self.floor(c, at(&widths, c))))
            .collect();
        while self.total_of(&widths) > self.theme.cols {
            // The column whose narrowing adds the fewest lines; of those, the one with the most
            // room to give.
            let narrowed = floors
                .iter()
                .filter(|&&(c, floor)| at(&widths, c) > floor)
                .min_by_key(|&&(c, floor)| {
                    let now = at(&widths, c);
                    (self.lines_of(c, now - 1), std::cmp::Reverse(now - floor))
                })?;
            *widths.get_mut(narrowed.0)? -= 1;
        }
        Some(widths)
    }

    /// A cell as the lines it takes: a wrapping column's text over as many as it needs, any
    /// other cell on one.
    fn stacked(&self, column: usize, cell: &Cell, room: usize) -> Vec<Cell> {
        match cell.as_slice() {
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

    /// The lines a column's cells take, all rows together, at a width.
    fn lines_of(&self, column: usize, cols: usize) -> usize {
        let rows = self.rows().filter_map(|(cells, frame)| {
            cells
                .get(column)
                .map(|cell| (cell, Self::lead(column, frame)))
        });
        rows.map(|(cell, lead)| self.stacked(column, cell, cols.saturating_sub(lead)).len())
            .sum()
    }

    /// The table under its heading, no newline at its end; as records where no table fits.
    pub fn render(&self, title: &str, tally: &[Piece]) -> String {
        let rows = self.rows().count();
        let widths = match self.fitted() {
            Some(widths)
                if self.wrapping().into_iter().all(|c| {
                    self.lines_of(c, widths.get(c).copied().unwrap_or(0)) <= TALL * rows
                }) =>
            {
                widths
            }
            _ => return self.records(title, tally),
        };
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
        let total = self.total_of(&widths).max(heading);

        let mut out = vec![theme.section(title, total, tally)];
        if !self.groups.is_empty() {
            out.push(self.group_line(&widths));
        }
        let headers = self
            .columns
            .iter()
            .zip(&widths)
            .map(|(column, &cols)| padded(&column.header, cols, column.align));
        let mut head = format!("  {}", headers.collect::<Vec<_>>().join(" "));
        if let Some((header, _)) = self.tail.as_ref().filter(|(header, _)| !header.is_empty()) {
            head = format!("{head} {header}");
        }
        out.push(theme.paint(Role::Head, &trimmed(head)));
        for line in self.ruled() {
            match line {
                Line::Rule => out.push(theme.rule(total)),
                Line::Divider(label, role) => out.push(self.divided(label, *role, total)),
                Line::Row(cells, frame) => self.draw(&mut out, cells, frame, &widths),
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

    /// The rows as records, for a width no table fits: each row's first cell, then a line for
    /// each other column with a value, its header (under its group's label) before it.
    fn records(&self, title: &str, tally: &[Piece]) -> String {
        let (theme, cols) = (self.theme, self.theme.cols);
        let key = |(c, column): (usize, &Column)| {
            let group = self
                .groups
                .iter()
                .rfind(|group| (group.first..=group.last).contains(&c));
            group.map_or_else(
                || column.header.clone(),
                |group| format!("{} {}", group.label, column.header),
            )
        };
        let keys: Vec<String> = self.columns.iter().enumerate().map(key).collect();
        let tail_header = self.tail.as_ref().map_or("", |(header, _)| header);
        let key_width = keys
            .iter()
            .skip(1)
            .map(|key| width(key))
            .chain([width(tail_header)])
            .max()
            .unwrap_or(0);
        let mut out = vec![theme.section(title, cols, tally)];
        for line in self.ruled() {
            let (cells, frame) = match line {
                Line::Rule => {
                    out.push(theme.rule(cols));
                    continue;
                }
                Line::Divider(label, role) => {
                    out.push(self.divided(label, *role, cols));
                    continue;
                }
                Line::Row(cells, frame) => (cells, frame),
            };
            let Some((first, others)) = cells.split_first() else {
                continue;
            };
            // A row under another keeps its indent.
            let (spaces, body) = (indented(&cell_text(first)).0, cell_text(first));
            let lead = width(&frame.prefix) + spaces;
            let heads: Vec<Cell> = match first.as_slice() {
                [(_, style)] => {
                    let room = cols.saturating_sub(2 + lead).max(WRAP_MIN);
                    let lines = wrap(indented(&body).1, room);
                    lines
                        .into_iter()
                        .map(|line| vec![(format!("{}{line}", " ".repeat(spaces)), *style)])
                        .collect()
                }
                _ => vec![first.clone()],
            };
            for (i, head) in heads.iter().enumerate() {
                let mark = if i == 0 {
                    self.mark(frame)
                } else {
                    " ".to_owned()
                };
                out.push(trimmed(format!(
                    "{mark} {}{}",
                    self.prefix(frame, i),
                    theme.painted(head)
                )));
            }
            let indent = " ".repeat(4 + lead);
            let room = cols
                .saturating_sub(indent.len() + key_width + 2)
                .max(WRAP_MIN);
            let mut field = |key: &str, lines: Vec<String>| {
                for (i, line) in lines.iter().enumerate() {
                    let key = padded(if i == 0 { key } else { "" }, key_width, Align::Left);
                    out.push(trimmed(format!(
                        "{indent}{}  {line}",
                        theme.paint(Role::Head, &key)
                    )));
                }
            };
            for (key, cell) in keys.iter().skip(1).zip(others) {
                match cell.as_slice() {
                    _ if ct_text::text::strip(&cell_text(cell)).is_empty() => {}
                    [(text, style)] => {
                        let lines = wrap(ct_text::text::strip(text), room);
                        field(
                            key,
                            lines.iter().map(|line| theme.paint(*style, line)).collect(),
                        );
                    }
                    pieces => field(key, vec![theme.painted(pieces)]),
                }
            }
            if !frame.tail.is_empty() {
                field(
                    tail_header,
                    vec![ct_text::text::strip(&frame.tail).to_owned()],
                );
            }
        }
        out.join("\n")
    }
}
