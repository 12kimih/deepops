//! What roles declare for a program: one JSON file each, in a directory.

use std::fs;
use std::path::Path;

use ct_text::text::of_file as text_of;
use ct_text::{Json, json};

use crate::said::of_file;

/// One declaration.
pub(crate) struct Declaration {
    /// Its file, as a message names it.
    pub(crate) path: String,
    /// The file's name without its ending.
    pub(crate) name: String,
    /// The object in it, or why there is none.
    pub(crate) entry: Result<Json, String>,
}

/// The declarations of a directory by their names; none where it cannot be read.
pub(crate) fn declarations(directory: &str) -> Vec<Declaration> {
    let place = written(directory);
    let entries = fs::read_dir(directory).into_iter().flatten();
    let mut names: Vec<String> = entries
        .map_while(Result::ok)
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .filter(|name| name.strip_suffix(".json").is_some())
        .collect();
    names.sort();
    let each = names.into_iter().map(|name| {
        let path = match place.as_str() {
            "." => name.clone(),
            "/" => format!("/{name}"),
            place => format!("{place}/{name}"),
        };
        Declaration {
            entry: read(Path::new(&path)),
            name: match name.strip_suffix(".json") {
                Some("") | None => name,
                Some(stem) => stem.to_owned(),
            },
            path,
        }
    });
    each.collect()
}

/// A path without its empty and "." parts, as a message names it.
pub(crate) fn written(path: &str) -> String {
    let parts: Vec<&str> = path
        .split('/')
        .filter(|part| !part.is_empty() && *part != ".")
        .collect();
    match (path.starts_with('/'), parts.is_empty()) {
        (true, _) => format!("/{}", parts.join("/")),
        (false, true) => ".".to_owned(),
        (false, false) => parts.join("/"),
    }
}

fn read(path: &Path) -> Result<Json, String> {
    let bytes = fs::read(path).map_err(|error| of_file(path, &error))?;
    let text = text_of(bytes).map_err(|error| error.to_string())?;
    let entry = json::parse(&text).map_err(|error| error.to_string())?;
    let kind = match entry {
        Json::Map(_) => return Ok(entry),
        Json::Null => "NoneType",
        Json::Bool(_) => "bool",
        Json::Int(_) | Json::Big(_) => "int",
        Json::Float(_) => "float",
        Json::Str(_) => "str",
        Json::List(_) => "list",
    };
    Err(format!("'{kind}' object has no attribute 'get'"))
}

/// Whether a name is one a metric may have: small letters, digits and underscores, no digit
/// first.
pub(crate) fn is_metric_name(name: &str) -> bool {
    // BUG(port): a newline at the end passes, as `$` of a pattern lets it.
    let name = name.strip_suffix('\n').unwrap_or(name);
    name.starts_with(|c: char| c.is_ascii_lowercase() || c == '_')
        && name
            .chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
}
