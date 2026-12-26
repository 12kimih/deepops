//! The apps a deploy declares, a file each, written by the role that writes its manifest.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use ct_site::config::Error as ConfigError;
use ct_sys::exits::Failure;
use ct_text::text::repr;
use ct_text::{Json, json};

use crate::rich::inline::identifier;

/// A Slack app as its role wrote it.
pub(super) struct App {
    pub(super) label: String,
    /// Its ID (A...), "" for one found from the bot token.
    pub(super) id: String,
    pub(super) manifest: Json,
}

impl App {
    /// The app in a file's text; `place` is named in what is wrong with it.
    fn read(text: &str, place: &str) -> Result<Self, ConfigError> {
        const FIELDS: [(&str, &str); 4] = [
            ("label", "str"),
            ("id", "str"),
            ("from_bot", "bool"),
            ("manifest", "dict"),
        ];
        let wrong = |what: String| ConfigError::Wrong {
            path: place.to_owned(),
            what,
        };
        let app = json::parse(text).map_err(|error| wrong(format!("not JSON: {error}")))?;
        let names = FIELDS.map(|(name, _)| name);
        let whole = app.as_map().is_some_and(|map| {
            map.len() == names.len() && names.iter().all(|name| map.contains_key(name))
        });
        if !whole {
            return Err(wrong(format!("an app is {{{}}}", names.join(", "))));
        }
        for (name, kind) in FIELDS {
            let fits = match app.get(name) {
                Json::Str(_) => kind == "str",
                Json::Bool(_) => kind == "bool",
                Json::Map(_) => kind == "dict",
                _ => false,
            };
            if !fits {
                return Err(wrong(format!("{name} is not a {kind}")));
            }
        }
        let id = app.get("id").text();
        if !id.is_empty() && !is_app_id(id) {
            return Err(wrong(format!("id {} is no app ID (A...)", repr(id))));
        }
        if id.is_empty() && !app.get("from_bot").truthy() {
            let what = "no id, and not found from the bot (from_bot)";
            return Err(wrong(what.to_owned()));
        }
        Ok(App {
            label: app.get("label").text().to_owned(),
            id: id.to_owned(),
            manifest: app.get("manifest").clone(),
        })
    }
}

// BUG(port): a line break after an app's ID or name passes, and goes to Slack with it.
fn without_line_end(text: &str) -> &str {
    text.strip_suffix('\n').unwrap_or(text)
}

pub(super) fn is_app_id(text: &str) -> bool {
    identifier(without_line_end(text), &['A']).is_some()
}

/// Whether an app may be named so: lowercase, digits, underscores.
pub(super) fn is_name(text: &str) -> bool {
    let text = without_line_end(text);
    let first = |c: char| c.is_ascii_lowercase() || c == '_';
    text.starts_with(first) && text.chars().all(|c| first(c) || c.is_ascii_digit())
}

/// An app's file not written yet: its name and its text, from standard input.
pub(super) struct Pending<'a> {
    pub(super) name: &'a str,
    pub(super) text: String,
}

/// The apps of a directory by their names, the pending one's text in place of its file.
pub(super) fn apps(
    directory: &Path,
    pending: Option<&Pending<'_>>,
) -> Result<BTreeMap<String, App>, Failure> {
    let mut files: Vec<PathBuf> = Vec::new();
    // A directory that is not there has no apps.
    for entry in fs::read_dir(directory).into_iter().flatten() {
        let path = entry
            .map_err(|error| Failure::file(directory, error))?
            .path();
        if path
            .extension()
            .is_some_and(|extension| extension == "json")
        {
            files.push(path);
        }
    }
    files.sort();
    let mut found = BTreeMap::new();
    for path in files {
        let name = path.file_stem().unwrap_or_default().to_string_lossy();
        if pending.is_some_and(|pending| pending.name == name) {
            continue;
        }
        let text = fs::read_to_string(&path).map_err(|error| Failure::file(&path, error))?;
        let app = App::read(&text, &path.to_string_lossy())?;
        found.insert(name.into_owned(), app);
    }
    if let Some(Pending { name, text }) = pending {
        let app = App::read(text, &format!("{name} (pending)"))?;
        found.insert((*name).to_owned(), app);
    }
    if let Some(name) = found.keys().find(|name| !is_name(name)) {
        return Err(Failure::CannotRun(format!(
            "{}: {} is no app name (lowercase, digits, underscores)",
            directory.display(),
            repr(name)
        )));
    }
    Ok(found)
}
