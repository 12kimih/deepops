//! Colour, glyphs, tables and the live view of the cluster's commands.
//!
//! Output carries no typographic punctuation: separators are spacing and colour, placeholders
//! ASCII. Widths are terminal columns, so a wide character never breaks alignment.

pub mod grid;
pub mod live;
pub mod measure;
pub mod palette;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;
mod terminfo;
pub mod theme;
