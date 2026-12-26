//! The LDAP directory's dumps, kept where the Slurm controller's are, the same way
//! ([`crate::sets`]).
//!
//! What is backed up: slapcat of the configuration (database 0) and of the tree (1), each
//! compressed as it streams (slapcat may run beside a running slapd with back-mdb). The tree
//! holds every password hash: each set is root's, or the destination owner's, mode 0700.
//!
//! The restore test loads both dumps with slapadd into a configuration and a database under a
//! scratch directory (the configuration's `olcDbDirectory` pointed there first, so the live
//! database is never written), then reads the restored tree back with slapcat: it passes when
//! every entry of the dump is there and the people branch is not empty.
//!
//! On 389 Directory Server the set is the instance's dse.ldif and an online export of its tree.
//! 389 imports only into an instance, offline, over the instance's own database, so the restore
//! test loads nothing: it reads the set back.

mod config;
mod dirsrv;
mod ldif;
mod openldap;

use std::fs::DirBuilder;
use std::path::Path;
use std::process::ExitCode;

use ct_sys::exits::{CANNOT_RUN, OK};
use ct_sys::output;

use crate::backup::written;
use crate::sets::publish::Values;
use crate::sets::run::{Refused, run};
use crate::sets::{Error, SUMS_FILE, sums};
use config::{Config, Server};

const NAME: &str = "ldap-backup";
const USAGE: &str = "    ldap-backup backup CONFIG.json        daily: dump, copy, prune, report
    ldap-backup restore-test CONFIG.json  monthly: load the newest set into a scratch
                                          server directory and count what came back
    ldap-backup publish CONFIG.json       at deploy: write the metrics for the configured destinations";

/// What the first word asks for.
type Action = fn(&Config) -> Result<u8, Error>;

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let words: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let (action, path): (Action, &str) = match words.as_slice() {
        ["backup", path] => (backup, path),
        ["restore-test", path] => (restore_test, path),
        ["publish", path] => (publish, path),
        _ => {
            output::say(USAGE);
            return ExitCode::from(CANNOT_RUN);
        }
    };
    run(NAME, || {
        let config = Config::load(path)?;
        action(&config).map_err(Refused::from)
    })
}

fn publish(config: &Config) -> Result<u8, Error> {
    config.plan.publish(Values::new())?;
    Ok(OK)
}

fn backup(config: &Config) -> Result<u8, Error> {
    config
        .plan
        .backup(|staging| build(config, staging), |_, _| true)
}

/// Both dumps, compressed, and their checksums; the file names.
fn build(config: &Config, staging: &Path) -> Result<Vec<&'static str>, Error> {
    match &config.server {
        Server::OpenLdap => openldap::dump(staging, config.plan.time)?,
        Server::Dirsrv { instance } => dirsrv::dump(instance, staging, config.plan.time)?,
    }
    let files = config.plan.producer.files;
    let sums = sums(staging, files)?;
    written(&staging.join(SUMS_FILE), sums.as_bytes())?;
    Ok(files.to_vec())
}

/// Fetches the first destination's newest set, verifies it, restores it and counts it.
fn restore_test(config: &Config) -> Result<u8, Error> {
    let made = |place: &Path, name: &str| {
        let path = place.join(name);
        let made = DirBuilder::new().create(&path);
        made.map(|()| path.clone())
            .map_err(|error| Error::file(&path, error))
    };
    config.plan.restore_test(
        config.plan.producer.files,
        |place| {
            let set = made(place, "set")?;
            made(place, "server")?;
            Ok(set)
        },
        |set| match &config.server {
            Server::OpenLdap => {
                let scratch = set.with_file_name("server");
                openldap::restore(set, &scratch, &config.suffix, config.plan.time)
            }
            Server::Dirsrv { .. } => dirsrv::read_back(set, &config.suffix),
        },
    )
}
