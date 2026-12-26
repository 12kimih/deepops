//! The configuration files of packages that were changed on the host.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

use ct_sys::exits::Failure;
use ct_text::text::{lines, words};

use super::packages::{Statuses, has_dpkg, is_shipped, query, shipped_digests};

/// The paths of a verification's lines ("??5?????? c /etc/x") whose digest differs.
fn differing(out: &str, configuration_alone: bool) -> BTreeSet<PathBuf> {
    lines(out)
        .into_iter()
        .filter(|line| line.chars().nth(2) == Some('5'))
        .filter(|line| !configuration_alone || line.contains(" c "))
        .filter_map(|line| words(line).last().map(PathBuf::from))
        .collect()
}

/// Every packaged configuration file that is not what its package ships: read whole, which takes
/// a while.
pub(crate) fn changed() -> Result<Vec<PathBuf>, Failure> {
    if !has_dpkg() {
        // rpm exits with the number of packages that differ: only its error: tells a database
        // that did not answer.
        let out = query(&["rpm", "-Va", "--configfiles"], Statuses::Any)?;
        return Ok(differing(&out, false).into_iter().collect());
    }
    // dpkg exits with 1 when one differs, 2 when it could not check.
    let out = query(&["dpkg", "--verify"], Statuses::Of(&[0, 1]))?;
    let found = differing(&out, true);
    if found.is_empty() {
        return Ok(Vec::new());
    }
    // It holds a file to every package that lists it, one removed but not purged too: the
    // installed package's word counts.
    let shipped = shipped_digests()?;
    let mut left = Vec::new();
    for path in found {
        let own = path.is_file()
            && is_shipped(&path, shipped.get(&path))
                .map_err(|error| Failure::file(&path, error))?;
        if !own {
            left.push(path);
        }
    }
    Ok(left)
}

fn is_there(path: &Path) -> bool {
    path.symlink_metadata().is_ok()
}

/// Those of the files found changed earlier that are changed now, read one by one. A file that
/// is gone is missing, not changed.
pub(crate) fn still_changed(paths: &[PathBuf]) -> Result<Vec<PathBuf>, Failure> {
    let present: Vec<&PathBuf> = paths.iter().filter(|path| is_there(path)).collect();
    if paths.is_empty() || (present.is_empty() && !has_dpkg()) {
        return Ok(Vec::new());
    }
    if !has_dpkg() {
        let names: Vec<String> = present
            .iter()
            .map(|path| path.to_string_lossy().into_owned())
            .collect();
        let mut argv = vec!["rpm", "-Vf", "--"];
        argv.extend(names.iter().map(String::as_str));
        let found = differing(&query(&argv, Statuses::Any)?, false);
        let present: BTreeSet<&PathBuf> = present.into_iter().collect();
        return Ok(found
            .into_iter()
            .filter(|path| present.contains(path))
            .collect());
    }
    let shipped = shipped_digests()?;
    // One that cannot be read went meanwhile.
    let changed = |path: &&PathBuf| matches!(is_shipped(path, shipped.get(*path)), Ok(false));
    Ok(present.into_iter().filter(changed).cloned().collect())
}
