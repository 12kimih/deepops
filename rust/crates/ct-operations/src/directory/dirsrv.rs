//! 389 Directory Server: its configuration's file and an online export of its tree.

use std::fs::{self, File};
use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::proc::{Call, How};
use ct_sys::time;
use flate2::{Compression, GzBuilder};

use super::ldif::{has_line, has_people};
use crate::sets::Error;
use crate::sets::destination::text;
use crate::sets::read::unpacked;

/// The configuration's dump and the tree's.
pub(super) const DUMPS: &[&str] = &[CONFIG, TREE];
const CONFIG: &str = "dirsrv-config.ldif.gz";
const TREE: &str = "dirsrv-data.ldif.gz";
/// The backend `roles/ldap_server` makes.
const BACKEND: &str = "userroot";

/// An export of the server's, removed when this goes: it holds every password hash.
struct Export(PathBuf);

impl Export {
    /// Its place in the directory the server writes its LDIF files in, one left there removed.
    fn of(instance: &str) -> Result<Self, Error> {
        let path = format!("/var/lib/dirsrv/slapd-{instance}/ldif/deepops-offhost.ldif");
        let export = Export(PathBuf::from(path));
        export.remove()?;
        Ok(export)
    }

    fn remove(&self) -> Result<(), Error> {
        match fs::remove_file(&self.0) {
            Err(error) if error.kind() != io::ErrorKind::NotFound => {
                Err(Error::file(&self.0, error))
            }
            _ => Ok(()),
        }
    }
}

pub(super) fn dump(instance: &str, staging: &Path, time: Duration) -> Result<(), Error> {
    let config = PathBuf::from(format!("/etc/dirsrv/slapd-{instance}/dse.ldif"));
    packed(&config, &staging.join(CONFIG), None)?;
    let export = Export::of(instance)?;
    let written = exported(instance, &export.0, time)
        .and_then(|()| packed(&export.0, &staging.join(TREE), Some("dirsrv-data.ldif")));
    export.remove()?;
    written
}

fn exported(instance: &str, path: &Path, time: Duration) -> Result<(), Error> {
    let path = text(path);
    let argv = [
        "dsconf", instance, "backend", "export", "-l", &path, BACKEND,
    ];
    match Call::new(argv, time).check() {
        Ok(_) => Ok(()),
        Err(failed) => Err(match &failed.how {
            How::Ended(raw) => {
                Error::Said(format!("dsconf backend export failed ({})", raw.status))
            }
            _ => failed.into(),
        }),
    }
}

/// Compresses a file, the name of what it was in the gzip header where one is given.
fn packed(from: &Path, into: &Path, name: Option<&str>) -> Result<(), Error> {
    let mut source = File::open(from).map_err(|error| Error::file(from, error))?;
    let file = File::create(into).map_err(|error| Error::file(into, error))?;
    let now = u32::try_from(time::seconds_now()).unwrap_or(0);
    let mut header = GzBuilder::new().mtime(now).operating_system(255);
    if let Some(name) = name {
        header = header.filename(name);
    }
    let mut out = header.write(file, Compression::best());
    io::copy(&mut source, &mut out)
        .and_then(|_| out.finish())
        .map(|_| ())
        .map_err(|error| Error::file(into, error))
}

/// What is wrong with a set, read without loading it.
pub(super) fn read_back(set: &Path, suffix: &str) -> Result<Vec<String>, Error> {
    let (config, tree) = (unpacked(&set.join(CONFIG))?, unpacked(&set.join(TREE))?);
    let mut problems = Vec::new();
    if !has_line(&config, &format!("nsslapd-suffix: {suffix}")) {
        problems.push(format!("{CONFIG}: no backend serves {suffix}"));
    }
    if !has_line(&tree, &format!("dn: {suffix}")) {
        problems.push(format!("{TREE}: no top entry {suffix}"));
    }
    if !has_people(&tree, suffix) {
        problems.push(format!("{TREE}: no one under ou=people"));
    }
    Ok(problems)
}
