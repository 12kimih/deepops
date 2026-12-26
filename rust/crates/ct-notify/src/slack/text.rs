//! What a message is written with: a value made safe, a gauge, a table, pages.

use ct_term::measure::width;
use ct_text::Json;
use ct_text::number;
use ct_text::text::{printable, rstrip};

use crate::rich::{self, inline};

/// Slack takes 50 blocks a message.
const MAX_BLOCKS: usize = 45;
/// The characters of shown text one reply of a thread holds: Slack refuses a message far longer,
/// and one this size is still read at a glance.
const MAX_PAGE: usize = 12000;
/// The blocks of a gauge.
pub const BAR_WIDTH: usize = 10;

/// A value from outside (a name, a path, a reason, a host's answer) as it is shown in a message:
/// `<!channel>` in a job's name would mention everyone. The one way such a value enters the
/// Markdown of [`crate::rich`].
pub fn escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '\\' | '*' | '_' | '`' | '[' | ']' | ':' => out.extend(['\\', c]),
            c => out.push(c),
        }
    }
    out
}

/// The same for a value that goes between backticks, where only a backslash and a backtick are
/// read: it reads the same in a terminal that prints the Markdown as it is. A line break, which
/// would end the span's line, is a space.
pub fn escape_code(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in printable(text).chars() {
        if matches!(c, '\\' | '`') {
            out.push('\\');
        }
        out.push(c);
    }
    if inline::has_entity(&out) {
        out.replace('&', "&amp;")
    } else {
        out
    }
}

/// A percent as a gauge of so many blocks with its figure, of one width whatever it is, known or
/// not. It is drawn full at 100% alone: 95% rounded up looked like a disk with no room.
pub fn bar(percent: Option<f64>, blocks: usize) -> String {
    let Some(percent) = percent else {
        return format!("{:<1$}", "-", blocks + 5);
    };
    let whole = i64::try_from(blocks).unwrap_or(i64::MAX);
    let part = percent.clamp(0.0, 100.0) / 100.0 * number::float(whole);
    let mut filled = number::round(part);
    if filled == whole && number::round(percent) < 100 {
        filled -= 1;
    }
    let filled = usize::try_from(filled).unwrap_or(0);
    let empty = blocks.saturating_sub(filled);
    format!("{}{} {percent:3.0}%", "█".repeat(filled), "░".repeat(empty))
}

/// A table of a fixed width in a code block. Cells may hold what users named: each is escaped after
/// it is padded, so the columns line up as Slack shows them. The columns of figures (`right`) are
/// set against their right edge.
pub fn table<H: AsRef<str>>(header: &[H], rows: &[Vec<String>], right: &[usize]) -> String {
    let header: Vec<String> = header.iter().map(|name| name.as_ref().to_owned()).collect();
    let widest = |at: usize| {
        let cells = rows.iter().chain([&header]).filter_map(|row| row.get(at));
        cells.map(|cell| width(cell)).max().unwrap_or(0)
    };
    let widths: Vec<usize> = (0..header.len()).map(widest).collect();
    let line = |row: &Vec<String>| {
        let cells = row.iter().zip(&widths).enumerate();
        let cells = cells.map(|(at, (cell, wide))| {
            let pad = " ".repeat(wide.saturating_sub(width(cell)));
            escape(&if right.contains(&at) {
                pad + cell
            } else {
                format!("{cell}{pad}")
            })
        });
        rstrip(&cells.collect::<Vec<_>>().join("  ")).to_owned()
    };
    let lines: Vec<String> = [&header].into_iter().chain(rows).map(line).collect();
    format!("```\n{}\n```", lines.join("\n"))
}

/// Blocks as the replies of a thread, in order, each within Slack's limits, under a title that is
/// numbered when there are several. Nothing is cut: a block longer than a page is one of its own.
pub fn pages(title: &str, blocks: &[Json]) -> Vec<super::Page> {
    let mut pages: Vec<Vec<Json>> = Vec::new();
    let mut page: Vec<Json> = Vec::new();
    let mut size = 0;
    for block in blocks {
        let length = rich::read(std::slice::from_ref(block)).chars().count();
        if !page.is_empty() && (page.len() >= MAX_BLOCKS || size + length > MAX_PAGE) {
            pages.push(std::mem::take(&mut page));
            size = 0;
        }
        page.push(block.clone());
        size += length;
    }
    if !page.is_empty() {
        pages.push(page);
    }
    let count = pages.len();
    let numbered = |i: usize| match count {
        1 => title.to_owned(),
        _ => format!("{title} ({}/{count})", i + 1),
    };
    let pages = pages.into_iter().enumerate();
    pages
        .map(|(i, blocks)| super::Page {
            text: numbered(i),
            blocks,
        })
        .collect()
}
