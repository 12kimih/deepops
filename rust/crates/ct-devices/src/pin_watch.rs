//! pin-watch: whether each download a role pins by its SHA-256 is still the one published.
//!
//! An administrator read a version and wrote its digest; nothing else tells anyone that the
//! published file moved past it. An address that does not answer publishes no match: a made-up
//! one would read as current or as moved. It is a metric, not a failure; a malformed declaration
//! is one, so that the deploy that wrote it fails.

use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_cli::run_main;
use ct_sys::digest::{self, Algorithm};
use ct_sys::exits::{CANNOT_RUN, Failure};
use ct_sys::{files, output};
use ct_text::text::repr;
use ct_web::Client;

use crate::declared::{declarations, is_metric_name};
use crate::said::{head, unforeseen};
use crate::values::Values;

const NAME: &str = "pin-watch";
const USAGE: &str = "    pin-watch DECLARED_DIR TEXTFILE [KEPT]";
const TIMEOUT: Duration = Duration::from_secs(30);
/// A digest in a label, as git shortens a commit: enough to tell two apart.
const SHORT: usize = 12;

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

/// A download, as it is declared.
struct Pin {
    name: String,
    url: String,
    sha256: String,
}

fn run(directory: &str, textfile: &Path, kept: Option<&Path>) -> Result<u8, Failure> {
    let (pins, problems) = pins(directory);
    let mut unread = Vec::new();
    let mut values = Values::default();
    for pin in &pins {
        let own = [("name", pin.name.as_str())];
        let published = published(&pin.url);
        values.put("pinned_download_readable", &own, published.is_ok());
        match published {
            Ok(published) => {
                let matches = published == pin.sha256;
                values.put("pinned_download_published_matches", &own, matches);
                values.put(
                    "pinned_download_info",
                    &[
                        ("name", &pin.name),
                        ("pinned", head(&pin.sha256, SHORT)),
                        ("published", head(&published, SHORT)),
                    ],
                    true,
                );
            }
            Err(why) => unread.push(format!("{}: {}: {why}", pin.name, pin.url)),
        }
    }
    files::write_textfile(textfile, &values.text(), kept)?;
    for line in problems.iter().chain(&unread) {
        output::say(line);
    }
    Ok(u8::from(!problems.is_empty()))
}

/// The declared downloads by name, and what is wrong with the other declarations.
fn pins(directory: &str) -> (Vec<Pin>, Vec<String>) {
    let mut found = Vec::new();
    let mut problems = Vec::new();
    for declaration in declarations(directory) {
        let path = &declaration.path;
        let mut wrong = |what: &str| problems.push(format!("{path}: {what}"));
        let entry = match declaration.entry {
            Ok(entry) => entry,
            Err(why) => {
                wrong(&why);
                continue;
            }
        };
        if !is_metric_name(&declaration.name) {
            wrong(&format!(
                "{} is not a name (lowercase, digits, underscores)",
                repr(&declaration.name)
            ));
            continue;
        }
        let url = entry.get("url").as_str();
        let Some(url) = url.filter(|url| url.starts_with("https://")) else {
            wrong("url must be an https URL");
            continue;
        };
        let Some(sha256) = entry.get("sha256").as_str().filter(|text| is_digest(text)) else {
            wrong("sha256 must be 64 lowercase hex digits");
            continue;
        };
        found.push(Pin {
            name: declaration.name,
            url: url.to_owned(),
            sha256: sha256.to_owned(),
        });
    }
    found.sort_by(|one, other| one.name.cmp(&other.name));
    (found, problems)
}

fn is_digest(text: &str) -> bool {
    // BUG(port): a newline at the end passes, as `$` of a pattern lets it, and never matches.
    let text = text.strip_suffix('\n').unwrap_or(text);
    text.len() == 64
        && text
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

/// The SHA-256 of what an address serves now, or why it gave nothing.
fn published(url: &str) -> Result<String, String> {
    let answer = Client::new(TIMEOUT)
        .get(url, &[], &[("User-Agent", "deepops-pin-watch")])
        .map_err(|error| error.to_string())?;
    if !answer.is_success() {
        return Err(format!("HTTP {} {}", answer.status, answer.reason));
    }
    Ok(digest::hex(Algorithm::Sha256, &answer.body))
}
