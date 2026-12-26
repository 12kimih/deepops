//! Text, numbers and JSON as the Python programs read and write them.
//!
//! What a program prints and reads is compared byte for byte with the Python's, so the places
//! where the two languages differ stand here, once, each judged by `ct-probe` on made-up values.

pub mod chars;
pub mod i18n;
pub mod json;
mod map;
pub mod number;
#[expect(unreachable_pub, reason = "written by a tool that does not know which of them the crate shows")]
#[allow(clippy::unreadable_literal, clippy::doc_markdown, reason = "written by a tool, from the Python")]
#[rustfmt::skip]
mod tables;
pub mod text;
#[allow(clippy::unreadable_literal, reason = "written by a tool")]
#[rustfmt::skip]
mod unicode;

pub use json::Json;
