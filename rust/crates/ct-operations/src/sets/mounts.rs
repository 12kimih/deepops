//! That a destination's file system is there before anything is written.

use std::fs;
use std::io;
use std::path::Path;
use std::time::Duration;

use ct_sys::mounts::{MOUNTINFO, Table, unescaped};
use ct_sys::proc::Call;
use ct_sys::shares;
use ct_text::text::{lines, lstrip, of_file, strip, words};

use super::Error;

const FSTAB: &str = "/etc/fstab";

/// The mount point a file system table keeps a path on: the longest above it, None when only
/// the root file system's is.
fn mount_point(path: &str, fstab: &str) -> Option<String> {
    let within = format!("{path}/");
    let above = lines(fstab)
        .into_iter()
        .filter(|line| !lstrip(line).starts_with('#'))
        .filter_map(|line| words(line).get(1).map(|point| unescaped(point)))
        .filter(|point| point.starts_with('/') && point != "/")
        .filter(|point| within.starts_with(&format!("{}/", point.trim_end_matches('/'))));
    // The first of the longest.
    above.reduce(|longest, point| {
        if point.chars().count() > longest.chars().count() {
            point
        } else {
            longest
        }
    })
}

/// Has what a path is kept on mounted, or fails: on the bare mount point the set would land on
/// the local disk and count as a backup. Asked for each destination, never in the unit: one file
/// server that was off cancelled the run whole, the other destination's copy with it. The mount
/// table is read and nothing on it touched, and a mounted one is asked for its answer: each step
/// after this has its own time, an hour of waiting for a file server that is gone, and the later
/// destinations' with it.
pub(super) fn mounted(path: &str, time: Duration) -> Result<(), Error> {
    mount(path, time)?;
    Ok(shares::require([path])?)
}

/// Mounts what a path is kept on, where it is not.
fn mount(path: &str, time: Duration) -> Result<(), Error> {
    // A host without one (a container) has no mount to wait for.
    let fstab = match fs::read(FSTAB) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        fstab => fstab.map_err(|error| Error::file(Path::new(FSTAB), error))?,
    };
    let fstab = of_file(fstab).map_err(|error| Error::Said(error.to_string()))?;
    let Some(point) = mount_point(path, &fstab) else {
        return Ok(());
    };
    let there = || -> Result<bool, Error> {
        let table = Table::read().map_err(|error| Error::file(Path::new(MOUNTINFO), error))?;
        let mount = table.at(Path::new(&point)).mount;
        Ok(mount.is_some_and(|mount| mount.point.as_os_str() == point.as_str()))
    };
    if there()? {
        return Ok(());
    }
    let escape = ["systemd-escape", "--path", "--suffix=mount", &point];
    let unit = Call::new(escape, time).check()?.text().stdout;
    Call::new(["systemctl", "start", strip(&unit)], time)
        .inherit()
        .check()?;
    if there()? {
        return Ok(());
    }
    Err(Error::Said(format!("{point} is not mounted")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_is_kept_on_the_longest_mount_above_it() {
        let fstab = "# srv:/old /old nfs\nUUID=1 / ext4\nUUID=2 /home ext4\nsrv:/s /scratch nfs rw 0 0\nUUID=3 none swap\n";
        let found = ["/scratch/.b", "/scratches", "/old/x", "/", "/home"]
            .map(|path| mount_point(path, fstab));
        let scratch = Some("/scratch".to_owned());
        assert_eq!(found, [scratch, None, None, None, Some("/home".to_owned())]);
    }
}
