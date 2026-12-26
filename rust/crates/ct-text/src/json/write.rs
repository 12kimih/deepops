//! A JSON value written as `json.dumps` writes it.

use std::fmt::Write as _;

use super::Json;
use crate::number;

/// How a value is written (`json.dumps`).
#[derive(Debug, Clone, Copy, Default)]
pub struct Style {
    /// Spaces a level, each item on its own line; None writes one line.
    pub indent: Option<usize>,
    /// Characters past ASCII as they are (`ensure_ascii=False`).
    pub unicode: bool,
    pub sort_keys: bool,
}

/// The value as `json.dumps` writes it.
pub fn dumps(value: &Json, style: Style) -> String {
    let mut out = String::new();
    write_value(&mut out, value, style, 0);
    out
}

fn write_value(out: &mut String, value: &Json, style: Style, level: usize) {
    match value {
        Json::Null => out.push_str("null"),
        Json::Bool(true) => out.push_str("true"),
        Json::Bool(false) => out.push_str("false"),
        Json::Int(n) => out.push_str(&n.to_string()),
        Json::Big(digits) => out.push_str(digits),
        Json::Float(f) if f.is_nan() => out.push_str("NaN"),
        Json::Float(f) if f.is_infinite() => {
            out.push_str(if *f > 0.0 { "Infinity" } else { "-Infinity" });
        }
        Json::Float(f) => out.push_str(&number::float_repr(*f)),
        Json::Str(text) => write_string(out, text, style.unicode),
        Json::List(items) => {
            write_items(out, ['[', ']'], items.iter(), style, level, |out, item| {
                write_value(out, item, style, level + 1);
            });
        }
        Json::Map(map) => {
            let mut entries: Vec<_> = map.iter().collect();
            if style.sort_keys {
                entries.sort_by_key(|&(key, _)| key);
            }
            write_items(
                out,
                ['{', '}'],
                entries.into_iter(),
                style,
                level,
                |out, (key, item)| {
                    write_string(out, key, style.unicode);
                    out.push_str(": ");
                    write_value(out, item, style, level + 1);
                },
            );
        }
    }
}

fn write_items<T>(
    out: &mut String,
    [open, close]: [char; 2],
    items: impl ExactSizeIterator<Item = T>,
    style: Style,
    level: usize,
    mut write: impl FnMut(&mut String, T),
) {
    out.push(open);
    let empty = items.len() == 0;
    let line = |out: &mut String, level: usize| {
        if let Some(indent) = style.indent {
            out.push('\n');
            out.extend(std::iter::repeat_n(' ', indent * level));
        }
    };
    for (i, item) in items.enumerate() {
        if i > 0 {
            out.push_str(if style.indent.is_some() { "," } else { ", " });
        }
        line(out, level + 1);
        write(out, item);
    }
    if !empty {
        line(out, level);
    }
    out.push(close);
}

fn write_string(out: &mut String, text: &str, unicode: bool) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x0c' => out.push_str("\\f"),
            '\x08' => out.push_str("\\b"),
            c if c >= ' ' && (c <= '~' || unicode) => out.push(c),
            c => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    let written = write!(out, "\\u{unit:04x}");
                    debug_assert!(written.is_ok(), "writing to a String cannot fail");
                }
            }
        }
    }
    out.push('"');
}
