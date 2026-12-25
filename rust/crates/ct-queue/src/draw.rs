//! What the tables share: a column's word for a kind of GPU, the marks of rows that are yours.

use ct_term::grid::Frame;
use ct_term::palette::Role;
use ct_term::theme::{Piece, Theme, piece};

/// "" for a figure in the singular, "s" else.
pub(crate) fn plural(n: usize) -> &'static str {
    if n == 1 { "" } else { "s" }
}

/// The frame of a row, marked when it is the reader's.
pub(crate) fn framed(theme: &Theme, own: bool) -> Frame {
    Frame {
        mark: own.then(|| mark(theme)),
        ..Frame::default()
    }
}

fn mark(theme: &Theme) -> Piece {
    piece(theme.glyphs.own, Role::Own)
}

/// The heading of a GPU type's columns, ANY for GPUs held without a type.
pub(crate) fn type_label(kind: &str) -> String {
    if kind.is_empty() {
        "ANY".to_owned()
    } else {
        kind.to_uppercase()
    }
}
