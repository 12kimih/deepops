//! A table's rows as records, for a width no table fits.

use super::{Align, Cell, Column, Grid, Line, WRAP_MIN, cell_text, padded, trimmed};
use crate::measure::{indented, width, wrap};
use crate::palette::Role;
use crate::theme::Piece;

impl Grid<'_> {
    /// The rows as records, for a width no table fits: each row's first cell, then a line for
    /// each other column with a value, its header (under its group's label) before it. A row
    /// whose first cell is empty goes on with the record above.
    pub(super) fn records(&self, title: &str, tally: &[Piece]) -> String {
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
                _ if ct_text::text::strip(&body).is_empty() => Vec::new(),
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
