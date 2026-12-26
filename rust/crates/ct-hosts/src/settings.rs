//! What a list or a number of a config holds, past the kind `require` checks of the whole.
//!
//! These programs carry out rules. An entry of the wrong shape that was passed over would leave
//! a rule that silently holds for nobody, or spares nobody: it is an error that names the key,
//! before anything is done.

use ct_site::config::Error;
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number::parse_int;
use ct_text::text::all_digits;

/// A config that says something else than it may.
pub(crate) fn wrong(path: &str, what: String) -> Failure {
    Failure::from(Error::Wrong {
        path: path.to_owned(),
        what,
    })
}

/// A config's object, or a section of it, with what an error says before a key's name.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Settings<'a> {
    pub(crate) path: &'a str,
    pub(crate) prefix: &'a str,
    pub(crate) map: &'a Map,
}

impl<'a> Settings<'a> {
    pub(crate) fn new(path: &'a str, map: &'a Map) -> Self {
        Settings {
            path,
            prefix: "",
            map,
        }
    }

    pub(crate) fn wrong(&self, key: &str, what: &str) -> Failure {
        wrong(self.path, format!("{}{key}{what}", self.prefix))
    }

    fn unfit(&self, key: &str, value: &Json, needed: &str) -> Failure {
        self.wrong(key, &format!(": {} is not {needed}", value.repr()))
    }

    /// A text, None where the key is absent.
    pub(crate) fn text(&self, key: &str) -> Result<Option<String>, Failure> {
        match self.map.get(key) {
            None => Ok(None),
            Some(Json::Str(text)) => Ok(Some(text.clone())),
            Some(other) => Err(self.unfit(key, other, "a text")),
        }
    }

    /// A whole number, None where the key is absent.
    pub(crate) fn whole(&self, key: &str) -> Result<Option<i64>, Failure> {
        match self.map.get(key) {
            None => Ok(None),
            Some(Json::Int(number)) => Ok(Some(*number)),
            Some(other) => Err(self.unfit(key, other, "a whole number of 64 bits")),
        }
    }

    /// The entries of a list, none where the key is absent.
    pub(crate) fn items(&self, key: &str) -> Result<&'a [Json], Failure> {
        match self.map.get(key) {
            None => Ok(&[]),
            Some(Json::List(items)) => Ok(items),
            Some(other) => Err(self.unfit(key, other, "a list")),
        }
    }

    /// A list of texts, none where the key is absent.
    pub(crate) fn texts(&self, key: &str) -> Result<Vec<String>, Failure> {
        let text = |item: &Json| match item {
            Json::Str(text) => Ok(text.clone()),
            other => Err(self.unfit(key, other, "a text")),
        };
        self.items(key)?.iter().map(text).collect()
    }

    /// The first and the last number of the people, each a number or its digits.
    pub(crate) fn people(&self, key: &str) -> Result<(i64, i64), Failure> {
        let number = |item: &Json| match item {
            Json::Int(number) => Some(*number),
            Json::Str(text) => parse_int(text).filter(|_| all_digits(text)),
            _ => None,
        };
        let numbers: Option<Vec<i64>> = self.items(key)?.iter().map(number).collect();
        match numbers.as_deref() {
            Some([first, last]) => Ok((*first, *last)),
            _ => Err(self.wrong(key, " is [first, last]")),
        }
    }
}

/// What a program says of a config, for its tests: the error of `load` on this text.
#[cfg(test)]
pub(crate) fn refused<T: std::fmt::Debug>(
    text: &str,
    load: impl Fn(&str) -> Result<T, Failure>,
) -> String {
    use std::sync::atomic::{AtomicUsize, Ordering};
    static NUMBER: AtomicUsize = AtomicUsize::new(0);
    let number = NUMBER.fetch_add(1, Ordering::Relaxed);
    let name = format!("ct-hosts-config-{}-{number}", std::process::id());
    let path = std::env::temp_dir().join(name);
    let path = path.to_str().unwrap();
    ct_sys::files::write_atomic(std::path::Path::new(path), text, 0o600).unwrap();
    let error = load(path).unwrap_err();
    std::fs::remove_file(path).unwrap();
    assert_eq!(error.status().0, ct_sys::exits::CANNOT_RUN, "{error}");
    error.to_string().replace(path, "CONFIG")
}
