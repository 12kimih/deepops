//! When each host's last line came to the log server, by the tree it writes them into:
//! TREE/CLIENT/DAY/syslog.log.
//!
//! One host that stopped sending is hidden by its own old lines until their age takes them.

use std::fs;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};

use ct_sys::exits::Failure;
use ct_text::chars::decimal;
use ct_text::number::{float, truncate};
use ct_text::text::of_file;
use ct_walk::open_directory;

use crate::tmpfiles_age;
use crate::values::Values;

/// The age rule of the log server's tree, on that host alone.
const RULES: &str = "deepops-rsyslog-server.conf";

/// The series of each client of the log server, where one of the tmpfiles.d files is its age
/// rule; an error in words of its own for one that holds no rules.
pub(crate) fn measure(paths: &[PathBuf], values: &mut Values) -> Result<(), Failure> {
    let own = |path: &&PathBuf| path.file_name().is_some_and(|name| name == RULES);
    for path in paths.iter().filter(own) {
        let bytes = fs::read(path).map_err(|error| Failure::file(path, error))?;
        // tmpfiles_age has read every file there: one that is no rules' ended the run.
        let text = of_file(bytes).unwrap_or_default();
        for tree in tmpfiles_age::paths(&text).unwrap_or_default() {
            for client in names(Path::new(&tree)) {
                if let Some(when) = last_line(&Path::new(&tree).join(&client)) {
                    values.put(
                        "rsyslog_server_client_last_line_timestamp_seconds",
                        &[("client", &client)],
                        truncate(when),
                    );
                }
            }
        }
    }
    Ok(())
}

/// When the last line in a client's directory was written, by its two newest days: a line may
/// still go to yesterday's file.
fn last_line(client: &Path) -> Option<f64> {
    let mut days = names(client);
    days.retain(|name| is_day(name));
    days.sort_unstable();
    let newest = days.iter().rev().take(2);
    // One that its age took since the look has no time.
    let written = newest.filter_map(|day| fs::metadata(client.join(day).join("syslog.log")).ok());
    written
        .map(|entry| float(entry.mtime()) + float(entry.mtime_nsec()) * 1e-9)
        .reduce(f64::max)
}

/// The names in a directory; none for one that is not there, or a file.
fn names(directory: &Path) -> Vec<String> {
    let open = open_directory(directory).ok();
    let listed = open.into_iter().flat_map(ct_walk::names);
    listed
        .map(|name| name.to_string_lossy().into_owned())
        .collect()
}

/// Whether a name is a day's: "2026-12-26".
fn is_day(name: &str) -> bool {
    let places = "0000-00-00".chars();
    name.chars().count() == places.clone().count()
        && name.chars().zip(places).all(|(own, place)| match place {
            '-' => own == '-',
            _ => decimal(own).is_some(),
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_day_is_a_whole_name() {
        assert!(is_day("2026-12-26"));
        for other in [
            "2026-12-2",
            "2026-12-26x",
            "2026/12/26",
            "20261226",
            "",
            "2026-1-026",
        ] {
            assert!(!is_day(other), "{other}");
        }
    }
}
