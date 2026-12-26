//! A JSON object: its keys in the order they came, as Python's dict has them.
//!
//! A reply of Slurm's is hundreds of thousands of objects of a few keys each, the same keys in
//! every record. So a small object is a list alone, searched from its start; keys are shared,
//! not copied; only a large one keeps an index.

use std::collections::HashMap;
use std::sync::Arc;

use crate::json::Json;

/// More keys than this are looked up in an index.
const LISTED: usize = 48;

/// The entries of an object, in their order.
pub(crate) type Iter<'a> =
    std::iter::Map<std::slice::Iter<'a, (Arc<str>, Json)>, fn(&(Arc<str>, Json)) -> (&str, &Json)>;

#[derive(Debug, Clone, Default)]
pub struct Map {
    entries: Vec<(Arc<str>, Json)>,
    /// The place of each key, for a large object.
    #[expect(
        clippy::box_collection,
        reason = "an object of any size is held in each value: its own must be small"
    )]
    index: Option<Box<HashMap<Arc<str>, usize>>>,
    /// The names of what was passed over as this was read (`json::parse_records`), one list
    /// for all the records that lack the same.
    left_out: Option<LeftOut>,
}

/// Names of fields passed over.
pub(crate) type LeftOut = Arc<[Arc<str>]>;

impl Map {
    pub fn new() -> Self {
        Map::default()
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    fn place(&self, key: &str) -> Option<usize> {
        match &self.index {
            Some(index) => index.get(key).copied(),
            None => self.entries.iter().position(|(own, _)| **own == *key),
        }
    }

    /// A field that was passed over as the text was read is no field that is not there: a
    /// program that asks for one would take the wrong figure for the right one, so it ends.
    pub fn get(&self, key: &str) -> Option<&Json> {
        let place = self.place(key);
        let left_out = |names: &LeftOut| names.iter().any(|name| **name == *key);
        assert!(
            place.is_some() || !self.left_out.as_ref().is_some_and(left_out),
            "the field {key} was left out as the reply was read: name it where it is read"
        );
        place
            .and_then(|place| self.entries.get(place))
            .map(|(_, value)| value)
    }

    pub fn get_mut(&mut self, key: &str) -> Option<&mut Json> {
        let place = self.place(key)?;
        self.entries.get_mut(place).map(|(_, value)| value)
    }

    pub fn contains_key(&self, key: &str) -> bool {
        self.place(key).is_some()
    }

    /// Puts a value: in the place of the key's earlier one, which is given back, else at the end.
    pub fn insert(&mut self, key: impl Into<Arc<str>>, value: Json) -> Option<Json> {
        let key = key.into();
        if let Some(own) = self.get_mut(&key) {
            return Some(std::mem::replace(own, value));
        }
        if let Some(index) = &mut self.index {
            index.insert(Arc::clone(&key), self.entries.len());
        }
        self.entries.push((key, value));
        if self.index.is_none() && self.entries.len() > LISTED {
            self.reindex();
        }
        None
    }

    /// Takes a value out, the others in their order.
    pub fn remove(&mut self, key: &str) -> Option<Json> {
        let place = self.place(key)?;
        let (_, value) = self.entries.remove(place);
        self.reindex();
        Some(value)
    }

    /// Keeps the entries a test holds for.
    pub fn retain(&mut self, mut keep: impl FnMut(&str, &Json) -> bool) {
        self.entries.retain(|(key, value)| keep(key, value));
        self.reindex();
    }

    fn reindex(&mut self) {
        let places = || {
            self.entries
                .iter()
                .enumerate()
                .map(|(place, (key, _))| (Arc::clone(key), place))
        };
        self.index = (self.entries.len() > LISTED).then(|| Box::new(places().collect()));
    }

    pub fn iter(&self) -> Iter<'_> {
        fn both((key, value): &(Arc<str>, Json)) -> (&str, &Json) {
            (key, value)
        }
        self.entries.iter().map(both)
    }

    pub fn keys(&self) -> impl Iterator<Item = &str> {
        self.entries.iter().map(|(key, _)| &**key)
    }

    pub fn values_mut(&mut self) -> impl Iterator<Item = &mut Json> {
        self.entries.iter_mut().map(|(_, value)| value)
    }

    pub(crate) fn leave_out(&mut self, names: LeftOut) {
        self.left_out = Some(names);
    }

    /// Gives back what a growing list held in reserve.
    pub(crate) fn shrink(&mut self) {
        self.entries.shrink_to_fit();
    }
}

/// The same keys with the same values, in any order.
impl PartialEq for Map {
    fn eq(&self, other: &Self) -> bool {
        self.len() == other.len()
            && self
                .iter()
                .all(|(key, value)| other.get(key) == Some(value))
    }
}

impl<K: Into<Arc<str>>> Extend<(K, Json)> for Map {
    fn extend<I: IntoIterator<Item = (K, Json)>>(&mut self, entries: I) {
        for (key, value) in entries {
            self.insert(key, value);
        }
    }
}

impl<K: Into<Arc<str>>> FromIterator<(K, Json)> for Map {
    fn from_iter<I: IntoIterator<Item = (K, Json)>>(entries: I) -> Self {
        let mut map = Map::new();
        map.extend(entries);
        map
    }
}

impl<'a> IntoIterator for &'a Map {
    type Item = (&'a str, &'a Json);
    type IntoIter = Iter<'a>;

    fn into_iter(self) -> Self::IntoIter {
        self.iter()
    }
}

impl IntoIterator for Map {
    type Item = (Arc<str>, Json);
    type IntoIter = std::vec::IntoIter<(Arc<str>, Json)>;

    fn into_iter(self) -> Self::IntoIter {
        self.entries.into_iter()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[should_panic(expected = "the field b was left out")]
    fn a_field_passed_over_is_not_taken_for_absent() {
        let records = crate::json::Records {
            list: "jobs",
            fields: &["a"],
        };
        let reply =
            crate::json::parse_records("{\"jobs\": [{\"a\": 1, \"b\": 2}]}", records).unwrap();
        let job = &reply.get("jobs").items()[0];
        assert_eq!((job.get("a"), job.get("c")), (&Json::Int(1), &Json::Null));
        job.get("b");
    }

    #[test]
    fn a_large_object_is_as_a_small_one() {
        let mut map: Map = (0..200).map(|n| (format!("k{n}"), Json::Int(n))).collect();
        assert_eq!(map.insert("k7", Json::Null), Some(Json::Int(7)));
        assert_eq!(map.remove("k3"), Some(Json::Int(3)));
        assert_eq!(
            (map.get("k4"), map.get("k3"), map.len()),
            (Some(&Json::Int(4)), None, 199)
        );
        map.retain(|key, _| key.len() == 2);
        assert_eq!(
            map.keys().collect::<Vec<_>>(),
            ["k0", "k1", "k2", "k4", "k5", "k6", "k7", "k8", "k9"]
        );
        assert_eq!(map.get("k7"), Some(&Json::Null));
    }
}
