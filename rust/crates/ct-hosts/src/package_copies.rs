//! `package-copies`: remove the copies package upgrades leave beside configuration files.
//!
//! dpkg, ucf and package scripts keep the version they replace and the one they would have
//! installed over a changed file, rpm the latter. Nothing reads them again, and every upgrade can
//! leave more. apt starts this after each dpkg run and dnf after each transaction, so an upgrade
//! cleans up after itself whoever ran it. An offer beside a file changed by hand stays, and so does
//! every copy of an editor's or a person's, and what rpm moved away: the host's own file. Each removal is printed with what the copy held against the file, never of a file
//! not readable by everyone.

use std::fs;
use std::io::ErrorKind;
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_sys::exits::{Failure, OK};
use ct_sys::output;

use crate::audit::copies::{self, Copy, Left, difference, superseded};
use crate::audit::files::Scripts;
use crate::audit::packages::{Owned, shipped_digests};
use crate::audit::{Claims, mount_table, shown};

const NAME: &str = "package-copies";
/// The host's own file as rpm moved it away, never a package's version.
const MOVED_AWAY: [&[u8]; 2] = [b".rpmsave", b".rpmorig"];

/// Whether a package manager left the copy as its own version of the file, or a spent one.
fn of_a_package(copy: &Copy) -> bool {
    let name = copy.path.as_os_str().as_bytes();
    matches!(copy.left, Left::Offer | Left::Replaced)
        && !MOVED_AWAY.iter().any(|end| name.ends_with(end))
}

fn run(root: &str, records: &str) -> Result<(), Failure> {
    let claims = if records.is_empty() {
        Claims::default()
    } else {
        Claims::read(Path::new(records))
    };
    let owned = Owned::by_packages()?;
    let shipped = shipped_digests()?;
    let copies = copies::found(root, &Scripts::default(), &mount_table()?);
    let copies = copies
        .into_iter()
        .filter(|copy| of_a_package(copy) && !owned.has(&copy.path));
    // Every difference is taken before the first copy goes: one may be another's file.
    let going: Vec<_> = copies
        .filter_map(|copy| {
            let why = superseded(&copy, &shipped, &claims.files)?;
            let held = difference(&copy.path);
            Some((copy.path, why, held))
        })
        .collect();
    for (path, why, held) in going {
        match fs::remove_file(&path) {
            Err(error) if error.kind() == ErrorKind::NotFound => continue,
            gone => gone.map_err(|error| Failure::file(&path, error))?,
        }
        output::write(&format!("removed {}: {why}\n{held}\n", shown(&path)))?;
    }
    Ok(())
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let parser = Parser::new(
        NAME,
        "Remove the copies upgrades leave in /etc.",
        vec![
            Arg::option(&["--records"]).default(""),
            Arg::option(&["--root"]).default("/etc"),
        ],
    );
    run_main(NAME, || {
        let given = parser.parse(arguments)?;
        let of = |name| given.text(name).unwrap_or_default();
        run(of("root"), of("records"))?;
        Ok(OK)
    })
}
