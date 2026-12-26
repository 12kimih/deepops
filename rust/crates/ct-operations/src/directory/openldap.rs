//! `OpenLDAP`'s own dumps, and a server directory made of them.

use std::fs::{DirBuilder, File};
use std::path::Path;
use std::time::Duration;

use ct_sys::proc::{Call, How};

use super::ldif::{entries, has_people};
use crate::backup::written;
use crate::sets::Error;
use crate::sets::destination::text;
use crate::sets::read::unpacked;

/// The configuration's dump and the tree's.
pub(super) const DUMPS: &[&str] = &[CONFIG, TREE];
const CONFIG: &str = "slapd-0.ldif.gz";
const TREE: &str = "slapd-1.ldif.gz";
/// The line that says where a database lies.
const DB_DIRECTORY: &[u8] = b"olcDbDirectory: ";

pub(super) fn dump(staging: &Path, time: Duration) -> Result<(), Error> {
    for (number, name) in ["0", "1"].into_iter().zip(DUMPS) {
        let path = staging.join(name);
        let file = File::create(&path).map_err(|error| Error::file(&path, error))?;
        let dump = "slapcat -n \"$1\" | gzip -c";
        let argv = ["bash", "-o", "pipefail", "-c", dump, "bash", number];
        if let Err(failed) = Call::new(argv, time).output_file(file).check() {
            return Err(match &failed.how {
                How::Ended(raw) => {
                    Error::Said(format!("slapcat -n {number} failed ({})", raw.status))
                }
                _ => failed.into(),
            });
        }
    }
    Ok(())
}

/// Loads a set into a server directory below a scratch one; what is wrong with it.
pub(super) fn restore(
    set: &Path,
    scratch: &Path,
    suffix: &str,
    time: Duration,
) -> Result<Vec<String>, Error> {
    let (config, tree) = (unpacked(&set.join(CONFIG))?, unpacked(&set.join(TREE))?);
    let lines = || config.split(|&byte| byte == b'\n');
    if lines()
        .filter(|line| line.starts_with(DB_DIRECTORY))
        .count()
        != 1
    {
        return Ok(vec![format!(
            "{CONFIG}: not one olcDbDirectory, so the restore cannot be kept off the live database"
        )]);
    }
    let (database, server) = (scratch.join("db"), scratch.join("slapd.d"));
    for directory in [&database, &server] {
        let made = DirBuilder::new().create(directory);
        made.map_err(|error| Error::file(directory, error))?;
    }
    let own = [DB_DIRECTORY, text(&database).as_bytes()].concat();
    let moved: Vec<&[u8]> = lines()
        .map(|line| {
            if line.starts_with(DB_DIRECTORY) {
                own.as_slice()
            } else {
                line
            }
        })
        .collect();
    let (config_file, tree_file) = (scratch.join("config.ldif"), scratch.join("tree.ldif"));
    written(&config_file, &moved.join(&b'\n'))?;
    written(&tree_file, &tree)?;
    let server = text(&server);
    let load = |options: &[&str], number: &str, file: &Path| {
        let argv = ["slapadd"].into_iter().chain(options.iter().copied());
        let file = text(file);
        let argv = argv.chain(["-n", number, "-F", &server, "-l", &file]);
        Call::new(argv, time).check()
    };
    load(&[], "0", &config_file)?;
    load(&["-q"], "1", &tree_file)?;
    let read = ["slapcat", "-o", "ldif_wrap=no", "-n", "1", "-F", &server];
    let back = Call::new(read, time).check()?.stdout;
    let mut problems = Vec::new();
    let (found, dumped) = (entries(&back), entries(&tree));
    if found != dumped {
        problems.push(format!("{found} entries restored of {dumped} in the dump"));
    }
    if !has_people(&back, suffix) {
        problems.push("no one under ou=people in the restored tree".to_owned());
    }
    Ok(problems)
}
