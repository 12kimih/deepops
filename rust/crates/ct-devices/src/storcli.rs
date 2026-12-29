//! Broadcom's `MegaRAID` CLI, asked for JSON.
//!
//! The Cache column of a virtual drive ("RWTD") is what it does now; its property "Write
//! Cache(initial setting)" is the policy it is set to, which the controller follows only while
//! the cache is protected. A drive set to write back always shows as an ordinary one there: only
//! the Cache column says it.

use std::collections::HashSet;
use std::fs::{self, DirBuilder};
use std::io;
use std::os::unix::fs::DirBuilderExt as _;
use std::path::PathBuf;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{self, Call};
use ct_text::text::{all_digits, strip};
use ct_text::{Json, json};
use indexmap::IndexMap;

use crate::said::{field, head, of_file, of_program, said};

/// It answers in seconds; a controller busy with a rebuild a little slower.
const TIMEOUT: Duration = Duration::from_mins(2);

/// What one controller said to a command.
#[derive(Debug, Clone)]
pub(crate) struct Answer {
    pub(crate) controller: String,
    /// None where it failed; an empty object where it did what was asked and shows nothing.
    pub(crate) data: Option<Json>,
    pub(crate) error: String,
}

/// The CLI of this host.
#[derive(Debug, Clone)]
pub(crate) struct Storcli(pub(crate) String);

impl Storcli {
    /// Each controller's answer to a command.
    pub(crate) fn ask(&self, words: &[&str]) -> Result<Vec<Answer>, Failure> {
        let place = Scratch::new().map_err(|(path, error)| {
            Failure::NoAnswer(format!("storcli: {}", of_file(&path, &error)))
        })?;
        let argv = [self.0.as_str()].into_iter().chain(words.iter().copied());
        let done = Call::new(argv.chain(["J"]), TIMEOUT)
            .directory(&place.0)
            .run()
            .map_err(|error| match error {
                proc::Error::Timeout(_) => Failure::NoAnswer(format!(
                    "storcli {}: no answer in {}s",
                    words.join(" "),
                    TIMEOUT.as_secs()
                )),
                proc::Error::Stopped => ct_sys::signals::check().err().unwrap_or(Failure::Closed),
                _ => Failure::NoAnswer(format!("storcli: {}", of_program(&error))),
            })?;
        let answer = json::parse(&done.stdout).map_err(|error| {
            let why = head(strip(&done.stderr), 200);
            Failure::NoAnswer(format!(
                "storcli {}: no JSON ({error}): {why}",
                words.join(" ")
            ))
        })?;
        Ok(answer.get("Controllers").items().iter().map(of).collect())
    }

    /// The same, or nothing where it gives no JSON: a part a controller lacks (no enclosure, no
    /// patrol read) leaves its series out, never the rest.
    pub(crate) fn optional(&self, words: &[&str]) -> Result<Vec<Answer>, Failure> {
        match self.ask(words) {
            Err(Failure::NoAnswer(_)) => Ok(Vec::new()),
            other => other,
        }
    }
}

fn of(controller: &Json) -> Answer {
    let status = controller.get("Command Status");
    let done = status.get("Status").as_str() == Some("Success");
    let details = status.get("Detailed Status").items().iter();
    let told: Vec<&str> = details
        .filter(|detail| detail.as_map().is_some())
        .map(|detail| detail.get("ErrMsg").text())
        .collect();
    let told = told.join("; ");
    let data = controller
        .find("Response Data")
        .cloned()
        .unwrap_or_else(|| json::object([]));
    Answer {
        controller: said(status.get("Controller")),
        data: Some(data).filter(|data| done && *data != Json::Null),
        error: if told.is_empty() {
            field(status, "Description")
        } else {
            told
        },
    }
}

/// A directory of one call's own: storcli writes its log, megabytes in time, where it runs.
struct Scratch(PathBuf);

impl Scratch {
    fn new() -> Result<Self, (PathBuf, io::Error)> {
        let place = std::env::temp_dir();
        let mut number = 0_u32;
        loop {
            let path = place.join(format!("storcli-{}-{number}", std::process::id()));
            match DirBuilder::new().mode(0o700).create(&path) {
                Ok(()) => return Ok(Scratch(path)),
                Err(error) if error.kind() == io::ErrorKind::AlreadyExists => number += 1,
                Err(error) => return Err((path, error)),
            }
        }
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        // A log left over in the temporary directory is the cleanup's of the host.
        drop(fs::remove_dir_all(&self.0));
    }
}

/// The Cache column of a virtual drive; a part it does not say is "".
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub(crate) struct Cache {
    pub(crate) read: &'static str,
    pub(crate) write: &'static str,
    pub(crate) io: &'static str,
}

impl Cache {
    pub(crate) fn of(column: &Json) -> Self {
        let text = strip(column.text());
        let (read, rest) = if let Some(rest) = text.strip_prefix("NR") {
            ("none", rest)
        } else if let Some(rest) = text.strip_prefix('R') {
            ("ahead", rest)
        } else {
            ("", text)
        };
        let write = ["AWB", "WB", "WT"]
            .into_iter()
            .find_map(|write| rest.strip_prefix(write).map(|rest| (write, rest)));
        let io = |rest| match rest {
            "" => Some(""),
            "C" => Some("cached"),
            "D" => Some("direct"),
            _ => None,
        };
        write
            .and_then(|(write, rest)| {
                Some(Cache {
                    read,
                    write,
                    io: io(rest)?,
                })
            })
            .unwrap_or_default()
    }
}

/// What a virtual drive is set to, in storcli's words.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub(crate) struct Properties {
    pub(crate) write: String,
    pub(crate) disk_cache: String,
    /// The operating system's name of it.
    pub(crate) device: String,
}

/// The drive groups with a hard disk, of a `/cN show all`. A hard disk ships with its own write
/// cache on, which a power cut empties; of an SSD's nothing is said: it may have power-loss
/// protection, and the controller refuses to turn it off ("SSD Physical drive is present").
pub(crate) fn spinning_groups(data: &Json) -> HashSet<String> {
    let disks = data.get("PD LIST").items().iter();
    disks
        .filter(|disk| disk.get("Med").as_str() == Some("HDD"))
        .map(|disk| said(disk.get("DG")))
        .collect()
}

/// The properties of each virtual drive, by its number, of a `/cN/vall show all`.
pub(crate) fn drive_properties(data: Option<&Json>) -> IndexMap<String, Properties> {
    let entries = data.and_then(Json::as_map).into_iter().flatten();
    entries
        .filter(|(_, properties)| properties.as_map().is_some())
        .filter_map(|(name, properties)| {
            let number = name.strip_prefix("VD")?.strip_suffix(" Properties")?;
            all_digits(number).then(|| {
                (
                    number.to_owned(),
                    Properties {
                        write: field(properties, "Write Cache(initial setting)"),
                        disk_cache: match properties.get("Disk Cache Policy") {
                            Json::Null => String::new(),
                            policy => said(policy),
                        },
                        device: field(properties, "OS Drive Name"),
                    },
                )
            })
        })
        .collect()
}

/// A path of a controller in a command: /c0, /c0/vall.
pub(crate) fn at(controller: &str, below: &str) -> String {
    format!("/c{controller}{below}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cache_column_is_read_whole_or_not_at_all() {
        let of = |text: &str| Cache::of(&text.into());
        assert_eq!(
            of("NRAWBC"),
            Cache {
                read: "none",
                write: "AWB",
                io: "cached"
            }
        );
        assert_eq!(of("WT").write, "WT");
        assert_eq!(of("RWTX"), Cache::default());
    }

    #[test]
    fn a_calls_directory_goes_with_it() {
        let path = {
            let place = Scratch::new().unwrap();
            assert!(place.0.is_dir());
            place.0.clone()
        };
        assert!(!path.exists());
    }
}
