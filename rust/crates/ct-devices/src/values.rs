//! The series of one run, by their names and labels.

use std::collections::BTreeMap;
use std::fmt::Display;

use ct_prom::textfile::{Series, render};
use ct_text::number::float_repr;

#[derive(Debug, Default)]
pub(crate) struct Values(BTreeMap<Series, String>);

impl Values {
    /// Puts a whole number, or a flag as 1 or 0, in place of what the series had.
    pub(crate) fn put(&mut self, name: &str, labels: &[(&str, &str)], value: impl Into<i64>) {
        self.said(name, labels, value.into());
    }

    pub(crate) fn float(&mut self, name: &str, labels: &[(&str, &str)], value: f64) {
        self.said(name, labels, float_repr(value));
    }

    /// Puts a value as it is written.
    pub(crate) fn said(&mut self, name: &str, labels: &[(&str, &str)], value: impl Display) {
        self.0.insert(Series::new(name, labels), value.to_string());
    }

    pub(crate) fn text(&self) -> String {
        render(&self.0)
    }
}
