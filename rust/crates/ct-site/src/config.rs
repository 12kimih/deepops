//! A tool's config file, read whole and checked before the tool acts.
//!
//! A mistake is one line naming the file and the key. A key the tool no longer reads is
//! accepted while configs written before may still have it; any other key is refused, since a
//! setting nothing reads does nothing.

use std::fs;
use std::io::{self, Read as _};

use ct_sys::exits::{Failure, reason};
use ct_text::Json;
use ct_text::json::{self, Map};
use ct_text::text;

/// The kind of value a key holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Text,
    Flag,
    Whole,
    /// A whole number or one with a fraction.
    Number,
    /// One with a fraction, be it 0: a whole number is refused.
    Fraction,
    List,
    Map,
    /// A number, or null for none.
    NumberOrNull,
    /// A list, or null for the tool's own.
    ListOrNull,
    /// A list, or the map a config written before has.
    ListOrMap,
}

impl Kind {
    /// The Python's name of the kind, which its messages have.
    pub fn name(self) -> &'static str {
        match self {
            Kind::Text => "str",
            Kind::Flag => "bool",
            Kind::Whole => "int",
            Kind::Number => "number",
            Kind::NumberOrNull => "number or null",
            Kind::ListOrNull => "list or null",
            Kind::ListOrMap => "list or dict",
            Kind::Fraction => "float",
            Kind::List => "list",
            Kind::Map => "dict",
        }
    }

    pub fn fits(self, value: &Json) -> bool {
        match self {
            Kind::Text => matches!(value, Json::Str(_)),
            Kind::Flag => matches!(value, Json::Bool(_)),
            Kind::Whole => matches!(value, Json::Int(_) | Json::Big(_)),
            Kind::Number => matches!(value, Json::Int(_) | Json::Big(_) | Json::Float(_)),
            Kind::Fraction => matches!(value, Json::Float(_)),
            Kind::List => matches!(value, Json::List(_)),
            Kind::Map => matches!(value, Json::Map(_)),
            Kind::NumberOrNull => matches!(value, Json::Null) || Kind::Number.fits(value),
            Kind::ListOrNull => matches!(value, Json::Null | Json::List(_)),
            Kind::ListOrMap => matches!(value, Json::List(_) | Json::Map(_)),
        }
    }
}

/// The keys of one config.
#[derive(Debug, Clone, Copy, Default)]
pub struct Keys<'a> {
    pub needed: &'a [(&'a str, Kind)],
    pub optional: &'a [(&'a str, Kind)],
    /// Accepted and read by nothing.
    pub retired: &'a [&'a str],
}

/// A config a tool cannot run with; its text names the file and the key.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("{path}: cannot be read: {}", reason(error))]
    Unread { path: String, error: io::Error },
    #[error("{path}: {what}")]
    Wrong { path: String, what: String },
}

impl From<Error> for Failure {
    fn from(error: Error) -> Self {
        Failure::CannotRun(error.to_string())
    }
}

/// The object in a file ("-": standard input, a preview's config not yet written).
pub fn read(path: &str) -> Result<Map, Error> {
    let wrong = |what: String| Error::Wrong {
        path: path.to_owned(),
        what,
    };
    let unread = |error| Error::Unread {
        path: path.to_owned(),
        error,
    };
    let bytes = if path == "-" {
        let mut bytes = Vec::new();
        io::stdin().read_to_end(&mut bytes).map_err(unread)?;
        bytes
    } else {
        fs::read(path).map_err(unread)?
    };
    let text = text::of_file(bytes).map_err(|error| wrong(format!("not JSON: {error}")))?;
    match json::parse(&text) {
        Ok(Json::Map(map)) => Ok(map),
        Ok(_) => Err(wrong("not a JSON object".to_owned())),
        Err(error) => Err(wrong(format!("not JSON: {error}"))),
    }
}

/// The config in a file, every needed key in it and each value of its kind.
pub fn require(path: &str, keys: Keys<'_>) -> Result<Map, Error> {
    let wrong = |what: String| Error::Wrong {
        path: path.to_owned(),
        what,
    };
    let mut config = read(path)?;
    for (key, kind) in keys.needed {
        if !config.get(key).is_some_and(|value| kind.fits(value)) {
            return Err(wrong(format!("{key} is missing or not a {}", kind.name())));
        }
    }
    for (key, kind) in keys.optional {
        if config.get(key).is_some_and(|value| !kind.fits(value)) {
            return Err(wrong(format!("{key} is not a {}", kind.name())));
        }
    }
    let known = |key: &str| {
        let mut named = keys
            .needed
            .iter()
            .chain(keys.optional)
            .map(|(name, _)| *name);
        key == "_comment" || keys.retired.contains(&key) || named.any(|name| name == key)
    };
    let mut unknown: Vec<&str> = config.keys().filter(|key| !known(key)).collect();
    if !unknown.is_empty() {
        unknown.sort_unstable();
        return Err(wrong(format!(
            "{}: not a setting of this tool",
            unknown.join(", ")
        )));
    }
    config.retain(|key, _| !keys.retired.contains(&key));
    Ok(config)
}
