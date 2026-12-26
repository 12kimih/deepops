//! JSON as Python's `json` reads and writes it, its error messages included.
//!
//! A reply is read once into [`Json`], only the fields asked for, and turned into a program's
//! own types at once. Python tells a missing key from a null and an integer from a float, and
//! the programs word their errors by that, so the value type keeps all of it.

mod read;
mod write;

pub use crate::map::Map;
use crate::number;
pub use read::{Error, Records, parse, parse_records};
pub use write::{Style, dumps};

#[derive(Debug, Clone, PartialEq, Default)]
pub enum Json {
    #[default]
    Null,
    Bool(bool),
    Int(i64),
    /// An integer past 64 bits, its digits as written.
    Big(String),
    Float(f64),
    Str(String),
    List(Vec<Json>),
    Map(Map),
}
static NULL: Json = Json::Null;

impl Json {
    /// The value at a key: null where the key is absent, or where this is no object.
    pub fn get(&self, key: &str) -> &Json {
        self.find(key).unwrap_or(&NULL)
    }

    /// The value at a key, None where the key is absent: what tells a missing field from a null.
    pub fn find(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Map(map) => map.get(key),
            _ => None,
        }
    }

    /// The value at the end of a path of keys, null where any is absent.
    pub fn dig(&self, path: &[&str]) -> &Json {
        path.iter().fold(self, |value, key| value.get(key))
    }

    /// The string, or "" for anything else (`value or ""`).
    pub fn text(&self) -> &str {
        self.as_str().unwrap_or_default()
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Json::Str(text) => Some(text),
            _ => None,
        }
    }

    pub fn as_int(&self) -> Option<i64> {
        match self {
            Json::Int(n) => Some(*n),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Json::Bool(b) => Some(*b),
            _ => None,
        }
    }

    /// An integer or a float as a float.
    pub fn as_float(&self) -> Option<f64> {
        match self {
            Json::Int(n) => Some(number::float(*n)),
            Json::Float(f) => Some(*f),
            _ => None,
        }
    }

    pub fn as_map(&self) -> Option<&Map> {
        match self {
            Json::Map(map) => Some(map),
            _ => None,
        }
    }

    /// The items of a list, none for anything else (`value or []`).
    pub fn items(&self) -> &[Json] {
        match self {
            Json::List(items) => items,
            _ => &[],
        }
    }

    /// Whether Python takes the value for true.
    pub fn truthy(&self) -> bool {
        match self {
            Json::Null => false,
            Json::Bool(b) => *b,
            Json::Int(n) => *n != 0,
            Json::Big(_) => true,
            Json::Float(f) => *f != 0.0,
            Json::Str(text) => !text.is_empty(),
            Json::List(items) => !items.is_empty(),
            Json::Map(map) => !map.is_empty(),
        }
    }

    /// `repr(value)`, as an error message shows it.
    pub fn repr(&self) -> String {
        match self {
            Json::Null => "None".to_owned(),
            Json::Bool(true) => "True".to_owned(),
            Json::Bool(false) => "False".to_owned(),
            Json::Int(n) => n.to_string(),
            Json::Big(digits) => digits.clone(),
            Json::Float(f) => number::float_repr(*f),
            Json::Str(text) => crate::text::repr(text),
            Json::List(items) => format!(
                "[{}]",
                items.iter().map(Json::repr).collect::<Vec<_>>().join(", ")
            ),
            Json::Map(map) => {
                let pairs: Vec<_> = map
                    .iter()
                    .map(|(k, v)| format!("{}: {}", crate::text::repr(k), v.repr()))
                    .collect();
                format!("{{{}}}", pairs.join(", "))
            }
        }
    }

    /// The value with every string in it made safe to print ([`crate::text::printable`]); the
    /// keys stay as they are.
    #[must_use]
    pub fn printable(mut self) -> Json {
        self.make_printable();
        self
    }

    fn make_printable(&mut self) {
        match self {
            Json::Str(text) if !text.chars().all(crate::chars::is_printable) => {
                *text = crate::text::printable(text);
            }
            Json::List(items) => items.iter_mut().for_each(Json::make_printable),
            Json::Map(map) => map.values_mut().for_each(Json::make_printable),
            _ => {}
        }
    }
}

/// An object of the pairs, in their order.
pub fn object<const N: usize>(pairs: [(&str, Json); N]) -> Json {
    Json::Map(pairs.into_iter().collect())
}

impl From<bool> for Json {
    fn from(value: bool) -> Self {
        Json::Bool(value)
    }
}

impl From<i64> for Json {
    fn from(value: i64) -> Self {
        Json::Int(value)
    }
}

impl From<f64> for Json {
    fn from(value: f64) -> Self {
        Json::Float(value)
    }
}

impl From<&str> for Json {
    fn from(value: &str) -> Self {
        Json::Str(value.to_owned())
    }
}

impl From<String> for Json {
    fn from(value: String) -> Self {
        Json::Str(value)
    }
}

impl<T: Into<Json>> From<Vec<T>> for Json {
    fn from(value: Vec<T>) -> Self {
        Json::List(value.into_iter().map(Into::into).collect())
    }
}

impl<T: Into<Json>> From<Option<T>> for Json {
    fn from(value: Option<T>) -> Self {
        value.map_or(Json::Null, Into::into)
    }
}
