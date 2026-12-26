//! Reads that refuse what is not of its kind. A figure read as 0, or a run left out, would make a
//! bill smaller or larger with nobody told.

use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;

/// A value that is not what it should be, and where it stands.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{place}: {key} is {found}, not {wanted}")]
pub struct Wrong {
    place: String,
    key: String,
    found: String,
    wanted: &'static str,
}

/// In a file: no run mends it.
impl From<Wrong> for Failure {
    fn from(why: Wrong) -> Self {
        Failure::CannotRun(why.to_string())
    }
}

/// The kind of a value, or a number that is none of the figures.
fn found(value: Option<&Json>) -> String {
    let kind = match value {
        None => "missing",
        Some(Json::Null) => "null",
        Some(Json::Bool(_)) => "true or false",
        Some(Json::Int(_) | Json::Big(_) | Json::Float(_)) => {
            return value.map(Json::repr).unwrap_or_default();
        }
        Some(Json::Str(_)) => "a text",
        Some(Json::List(_)) => "a list",
        Some(Json::Map(_)) => "an object",
    };
    kind.to_owned()
}

/// An object and the words for where it stands.
#[derive(Debug, Clone)]
pub(crate) struct Entry<'a> {
    of: &'a Map,
    place: String,
}

impl<'a> Entry<'a> {
    pub(crate) fn new(value: &'a Json, place: impl Into<String>) -> Result<Self, Wrong> {
        let place = place.into();
        match value {
            Json::Map(of) => Ok(Entry { of, place }),
            other => Err(Wrong {
                place,
                key: "it".to_owned(),
                found: found(Some(other)),
                wanted: "an object",
            }),
        }
    }

    /// What follows the place in the words of an error: "jobs[3] (run `100_5`)".
    pub(crate) fn named(mut self, name: &str) -> Self {
        self.place = format!("{} ({name})", self.place);
        self
    }

    pub(crate) fn has(&self, key: &str) -> bool {
        self.of.get(key).is_some()
    }

    pub(crate) fn wrong(&self, key: &str, wanted: &'static str) -> Wrong {
        Wrong {
            place: self.place.clone(),
            key: key.to_owned(),
            found: found(self.of.get(key)),
            wanted,
        }
    }

    fn read<T>(
        &self,
        key: &str,
        wanted: &'static str,
        kind: impl FnOnce(&'a Json) -> Option<T>,
    ) -> Result<T, Wrong> {
        let value = self.of.get(key).and_then(kind);
        value.ok_or_else(|| self.wrong(key, wanted))
    }

    /// An amount: a number 0 or more, and not without an end.
    pub(crate) fn amount(&self, key: &str) -> Result<f64, Wrong> {
        let amount = |value: &Json| {
            let value = value.as_float()?;
            (value.is_finite() && value >= 0.0).then_some(value)
        };
        self.read(key, "a number 0 or more", amount)
    }

    pub(crate) fn whole(&self, key: &str) -> Result<i64, Wrong> {
        self.read(key, "a whole number", Json::as_int)
    }

    pub(crate) fn flag(&self, key: &str) -> Result<bool, Wrong> {
        self.read(key, "true or false", Json::as_bool)
    }

    pub(crate) fn text(&self, key: &str) -> Result<&'a str, Wrong> {
        self.read(key, "a text", Json::as_str)
    }

    pub(crate) fn list(&self, key: &str) -> Result<&'a [Json], Wrong> {
        let list = |value: &'a Json| match value {
            Json::List(items) => Some(items.as_slice()),
            _ => None,
        };
        self.read(key, "a list", list)
    }

    pub(crate) fn texts(&self, key: &str) -> Result<Vec<String>, Wrong> {
        let texts = self.list(key)?.iter();
        let texts: Option<_> = texts.map(|text| text.as_str().map(str::to_owned)).collect();
        texts.ok_or_else(|| Wrong {
            place: self.place.clone(),
            key: key.to_owned(),
            found: "a list of other things".to_owned(),
            wanted: "one of texts",
        })
    }

    /// The object under a key.
    pub(crate) fn row(&self, key: &str) -> Result<Entry<'a>, Wrong> {
        let of = self.read(key, "an object", Json::as_map)?;
        let place = format!("{}: {key}", self.place);
        Ok(Entry { of, place })
    }

    /// The objects of a list, each with its place in it.
    pub(crate) fn rows(&self, key: &str) -> Result<Vec<Entry<'a>>, Wrong> {
        let items = self.list(key)?.iter().enumerate();
        items
            .map(|(at, item)| Entry::new(item, format!("{}: {key}[{at}]", self.place)))
            .collect()
    }

    /// The name and the object of each entry of an object of objects.
    pub(crate) fn each(&self) -> Result<Vec<(String, Entry<'a>)>, Wrong> {
        let entries = self.of.iter().map(|(name, value)| {
            let row = Entry::new(value, format!("{}.{name}", self.place))?;
            Ok((name.to_string(), row))
        });
        entries.collect()
    }

    /// The name and the text of each entry.
    pub(crate) fn each_text(&self) -> Result<Vec<(String, String)>, Wrong> {
        let names = self.of.iter().map(|(name, _)| name);
        names
            .map(|name| Ok((name.to_string(), self.text(name)?.to_owned())))
            .collect()
    }

    /// The same, for what Slurm leaves out or empty where there is nothing: None then.
    pub(crate) fn given(&self, key: &str) -> Option<&'a Json> {
        self.of.get(key).filter(|value| **value != Json::Null)
    }

    pub(crate) fn whole_or_none(&self, key: &str) -> Result<i64, Wrong> {
        self.given(key).map_or(Ok(0), |_| self.whole(key))
    }

    pub(crate) fn text_or_none(&self, key: &str) -> Result<&'a str, Wrong> {
        self.given(key).map_or(Ok(""), |_| self.text(key))
    }
}
