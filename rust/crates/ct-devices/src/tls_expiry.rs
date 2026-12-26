//! tls-expiry: when each certificate a role declared runs out, as `node_exporter` metrics.
//!
//! A certificate's path may be a pattern, where a program names its file itself: the newest file
//! that matches is the one in use. A file that cannot be read, or has no certificate in it,
//! publishes no expiry: a made-up one would read as expired. A missing certificate is a metric,
//! not a failure; a malformed declaration is one, so that the deploy that wrote it fails.

mod der;

use std::fs;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::{CANNOT_RUN, Failure};
use ct_sys::{files, output};
use ct_text::number::float;
use ct_text::text::repr;
use ct_walk::{has_magic, matching};

use der::Validity;

use crate::declared::{declarations, is_metric_name, written};
use crate::said::{of_file, unforeseen};
use crate::values::Values;

const NAME: &str = "tls-expiry";
const USAGE: &str = "    tls-expiry DECLARED_DIR TEXTFILE [KEPT]";

pub(crate) fn main(words: &[String]) -> ExitCode {
    let (declared, textfile, kept) = match words {
        [declared, textfile] => (declared, textfile, None),
        [declared, textfile, kept] => (declared, textfile, Some(kept)),
        _ => {
            output::say(USAGE);
            return ExitCode::from(CANNOT_RUN);
        }
    };
    let kept = kept.filter(|kept| !kept.is_empty()).map(Path::new);
    run_main(NAME, || {
        run(declared, Path::new(textfile), kept).map_err(|failure| unforeseen(NAME, failure))
    })
}

fn run(directory: &str, textfile: &Path, kept: Option<&Path>) -> Result<u8, Failure> {
    let mut problems = Vec::new();
    let mut unread = Vec::new();
    let mut values = Values::default();
    for declaration in declarations(directory)? {
        let (path, service) = (&declaration.path, &declaration.name);
        let certificate = match declaration.entry {
            Ok(entry) => entry.get("cert").as_str().map(str::to_owned),
            Err(why) => {
                problems.push(format!("{path}: {why}"));
                continue;
            }
        };
        if !is_metric_name(service) {
            problems.push(format!(
                "{path}: {} is not a metric name part",
                repr(service)
            ));
            continue;
        }
        let Some(certificate) = certificate.filter(|certificate| certificate.starts_with('/'))
        else {
            problems.push(format!("{path}: cert must be an absolute path"));
            continue;
        };
        let validity = validity(&certificate);
        values.put(
            &format!("{service}_tls_cert_readable"),
            &[],
            validity.is_ok(),
        );
        match validity {
            Ok(times) => {
                for (which, seconds) in [("after", times.not_after), ("before", times.not_before)] {
                    let name = format!("{service}_tls_cert_not_{which}_seconds");
                    values.put(&name, &[], seconds);
                }
            }
            Err(why) => unread.push(format!("{service}: {certificate}: {why}")),
        }
    }
    files::write_textfile(textfile, &values.text(), kept)?;
    for line in problems.iter().chain(&unread) {
        output::say(line);
    }
    Ok(u8::from(!problems.is_empty()))
}

/// From when to when the certificate of the file in use holds that ends first, or why that is not
/// known.
fn validity(certificate: &str) -> Result<Validity, String> {
    let path = current(certificate)?;
    let bytes = fs::read(&path).map_err(|error| of_file(&path, &error))?;
    der::earliest(&bytes).map_err(|error| error.to_string())
}

/// The file a declaration names: itself, or of a pattern the newest that matches it.
fn current(certificate: &str) -> Result<PathBuf, String> {
    if !has_magic(certificate) {
        return Ok(PathBuf::from(written(certificate)));
    }
    let mut newest: Option<(f64, String)> = None;
    let unread = |failure| match failure {
        Failure::File {
            path: Some(path),
            error,
        } => of_file(&path, &error),
        other => other.to_string(),
    };
    for path in matching(certificate).map_err(unread)? {
        let path = written(&path.to_string_lossy());
        let entry = fs::metadata(&path).map_err(|error| of_file(Path::new(&path), &error))?;
        // In the same fraction of a second the later name is the newest.
        let at = float(entry.mtime()) + float(entry.mtime_nsec()) * 1e-9;
        let newer = newest
            .as_ref()
            .is_none_or(|(then, name)| (at, &path) > (*then, name));
        if newer {
            newest = Some((at, path));
        }
    }
    newest
        .map(|(_, path)| PathBuf::from(path))
        .ok_or_else(|| format!("no file matches {certificate}"))
}
