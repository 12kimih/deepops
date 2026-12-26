//! A repository brought in step with its upstream.

use std::fs;
use std::path::Path;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, How};
use ct_text::text::words;

use super::config::{Config, Repository};
use crate::folders;
use crate::sets::Temporary;

/// The directory of a repository's metadata.
pub(super) const METADATA: &str = "repodata";
/// One repository's fetch at most: a first one of tens of GB at the throttle's rate.
const TIMEOUT: Duration = Duration::from_hours(6);

/// Fetches a repository into a directory; the inner error says which step failed.
pub(super) fn fetch(
    repository: &Repository,
    into: &Path,
    config: &Config,
) -> Result<Result<(), String>, Failure> {
    folders::make(into, 0o755)?;
    let metadata = into.join(METADATA);
    // The metadata of this run alone: upstream's, then rewritten for what came.
    folders::clear(&metadata);
    let into = into.to_string_lossy();
    // An install root nothing is installed into, for the repository's own keys.
    let keyring = Temporary::anywhere("package-mirror-")?;
    let root = keyring.path.to_string_lossy();
    let steps = [
        ("reading its gpgkey", import(repository, &root)),
        ("reposync", reposync(repository, &into, &root, config)),
        ("createrepo_c", createrepo(&into)),
    ];
    let mut last = "";
    for (step, argv) in steps {
        last = step;
        if let Some(why) = run(argv)? {
            return Ok(Err(format!("{step} failed ({why})")));
        }
    }
    Ok(if metadata.join("repomd.xml").is_file() {
        Ok(())
    } else {
        Err(format!("{last} failed (0)"))
    })
}

/// Runs a step; how it failed, None where it did not.
fn run(argv: Vec<String>) -> Result<Option<String>, Failure> {
    let program = argv.first().cloned().unwrap_or_default();
    match Call::new(argv, TIMEOUT).input(Vec::new()).inherit().check() {
        Ok(_) => Ok(None),
        Err(failed) => match failed.how {
            How::Ended(raw) => Ok(Some(raw.status.to_string())),
            How::Timeout(limit) => Ok(Some(format!("timeout after {} s", limit.as_secs()))),
            How::NotStarted(error) => Err(Failure::file(program, error)),
            How::Stopped => {
                ct_sys::signals::check()?;
                Ok(Some("interrupted".to_owned()))
            }
        },
    }
}

/// A repository's keys (URLs or paths apart by a space) into the rpm keyring of an empty root.
/// reposync looks a package's key up there and reads no gpgkey of the repository: on the host's
/// own keyring it took a package any key the host trusts had signed, and removed every package of
/// a repository whose key the host does not hold.
fn import(repository: &Repository, root: &str) -> Vec<String> {
    ["rpmkeys", "--root", root, "--import"]
        .into_iter()
        .chain(words(&repository.key))
        .map(str::to_owned)
        .collect()
}

/// dnf reposync for one repository alone: from its URL (no .repo file of the host is read for
/// it), its packages checked against the keyring of `root` (the release is read from the host, as
/// there is none in it), the host's excludes ignored (a mirror is the repository's, not the
/// host's choice), modular packages not filtered, its metadata kept, what upstream dropped
/// deleted. With architectures, those alone, so --delete removes a package of another that an
/// earlier run fetched.
fn reposync(repository: &Repository, into: &str, root: &str, config: &Config) -> Vec<String> {
    let name = &repository.name;
    let mut argv = ["dnf", "-q", "-y"].map(str::to_owned).to_vec();
    argv.extend([
        format!("--installroot={root}"),
        "--releasever=/".to_owned(),
        "reposync".to_owned(),
        format!("--repofrompath={name},{}", repository.url),
        format!("--repo={name}"),
        format!("--setopt={name}.gpgcheck=1"),
        format!("--setopt={name}.module_hotfixes=1"),
        format!("--setopt={name}.skip_if_unavailable=0"),
    ]);
    argv.extend(
        [
            "--disableexcludes=all",
            "--gpgcheck",
            "--download-metadata",
            "--delete",
            "--remote-time",
            "--norepopath",
        ]
        .map(str::to_owned),
    );
    argv.push(format!("--download-path={into}"));
    if !config.throttle.is_empty() {
        argv.push(format!("--setopt=throttle={}", config.throttle));
    }
    if repository.newest_only {
        argv.push("--newest-only".to_owned());
    }
    argv.extend(config.arches.iter().map(|arch| format!("--arch={arch}")));
    argv
}

/// `createrepo_c` over what reposync fetched. reposync's metadata is upstream's, which lists every
/// version and architecture upstream holds, while only some were fetched, and dnf ends with an
/// error on a package it lists that is missing. The entry of each unchanged package is reused,
/// the additional metadata (updateinfo, comps, modules) kept, and no file of the metadata it
/// replaces.
fn createrepo(into: &str) -> Vec<String> {
    [
        "createrepo_c",
        "-q",
        "--update",
        "--retain-old-md",
        "0",
        into,
    ]
    .map(str::to_owned)
    .to_vec()
}

/// The packages in a repository's directory, 0 where there is none (never fetched); one that
/// cannot be read is an error, never one without packages.
pub(super) fn count_packages(directory: &Path) -> Result<u64, Failure> {
    if directory.is_dir() {
        packages_below(directory)
    } else {
        Ok(0)
    }
}

fn packages_below(directory: &Path) -> Result<u64, Failure> {
    let failed = |error| Failure::file(directory, error);
    let mut found = 0;
    for entry in fs::read_dir(directory).map_err(failed)? {
        let entry = entry.map_err(failed)?;
        let path = entry.path();
        if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            found += packages_below(&path)?;
            continue;
        }
        let package = entry.file_name().to_string_lossy().ends_with(".rpm");
        // A link to a directory is no file, and not gone into.
        found += u64::from(package && !path.is_dir());
    }
    Ok(found)
}
