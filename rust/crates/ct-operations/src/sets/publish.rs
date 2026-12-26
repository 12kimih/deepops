//! The metrics of the backups: each destination's last run, and the restore test's.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use ct_prom::textfile::{Series, parse, render};
use ct_sys::{files, time};
use ct_text::text::of_file;

use super::destination::Destination;
use super::{Error, Producer};

/// What one command found, to be merged into what the others did.
pub(crate) type Values = BTreeMap<Series, String>;

/// Where a producer's metrics go, and where its runs work.
#[derive(Debug, Clone)]
pub(crate) struct Places {
    pub(crate) work: PathBuf,
    /// The textfile `node_exporter` reads, usually in memory.
    pub(crate) textfile: PathBuf,
    /// The same, kept on disk.
    pub(crate) kept: PathBuf,
}

impl Producer {
    /// A series of this producer's own, of one destination or of none.
    pub(crate) fn series(&self, name: &str, destination: Option<&Destination>) -> Series {
        let labels: Vec<(&str, &str)> = destination
            .iter()
            .map(|destination| ("destination", destination.path.as_str()))
            .collect();
        Series::new(&format!("{}{name}", self.prefix), &labels)
    }

    /// Whether a kept series belongs to a destination no longer configured.
    fn is_stale(&self, series: &Series, destinations: &[Destination]) -> bool {
        let mut labels = series.labels.iter();
        series.name.starts_with(self.prefix)
            && labels
                .find(|(key, _)| key == "destination")
                .is_some_and(|(_, path)| !destinations.iter().any(|own| own.path == *path))
    }
}

/// Merges the values into the kept metrics (the other command's series stay, those of removed
/// destinations go) and copies them into the textfile directory.
///
/// Each destination, and the restore test, also gets the time it was first configured, kept from
/// then on: the staleness alerts count from the last success or, while there is none, from that.
pub(crate) fn publish(
    producer: &Producer,
    places: &Places,
    destinations: &[Destination],
    values: Values,
) -> Result<(), Error> {
    let mut merged = read(&places.kept)?;
    merged.retain(|series, _| !producer.is_stale(series, destinations));
    merged.extend(values);
    let now = time::seconds_now().to_string();
    let configured = "destination_configured_timestamp_seconds";
    let first = destinations
        .iter()
        .map(|destination| producer.series(configured, Some(destination)))
        .chain([producer.series("restore_test_configured_timestamp_seconds", None)]);
    for series in first {
        merged.entry(series).or_insert_with(|| now.clone());
    }
    files::write_textfile(&places.textfile, &render(&merged), Some(&places.kept))?;
    Ok(())
}

fn read(path: &Path) -> Result<Values, Error> {
    if !path.exists() {
        return Ok(Values::new());
    }
    let kept = fs::read(path).map_err(|error| Error::file(path, error))?;
    let kept = of_file(kept).map_err(|error| Error::Said(error.to_string()))?;
    Ok(parse(&kept))
}
