//! Where enroot and podman keep each user's files, from their own settings.
//!
//! `container_conf enroot CONF KEY` and `container_conf podman CONF` print the value as the file
//! has it, for the user's shell to expand ("$(id -u)", "$UID"), with status 1 where nothing sets
//! it: the tool's built-in default is then in use.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::LazyLock;

use ct_sys::exits::{AT_RISK, CANNOT_RUN, OK};
use ct_sys::{output, procfs};
use ct_text::text::{lines, strip};
use regex::Regex;

use crate::fixed;

/// `IFS=$' \t=' read -r key value`, as enroot reads its settings.
static SETTING: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"^[ \t]*([^ \t=]+)(?:[ \t]*=[ \t]*|[ \t]+)(.*?)[ \t]*$"));
static STORAGE: LazyLock<Regex> =
    LazyLock::new(|| fixed(r#"^rootless_storage_path\s*=\s*"([^"]*)"$"#));

/// A text file as Python's text mode reads it, every line end a newline.
fn text(path: &Path) -> Option<String> {
    let text = procfs::read(path)?;
    Some(text.replace("\r\n", "\n").replace('\r', "\n"))
}

/// A key's value as enroot reads it: enroot.conf, then enroot.conf.d/*.conf in the order of
/// their names, the first setting that is not empty winning, and a last line without its newline
/// not read.
pub(crate) fn enroot_value(conf: &Path, key: &str) -> Option<String> {
    let mut directory = conf.as_os_str().to_owned();
    directory.push(".d");
    // Without the directory there is the one file.
    let entries = fs::read_dir(directory)
        .into_iter()
        .flatten()
        .filter_map(Result::ok);
    let mut more: Vec<PathBuf> = entries
        .filter(|entry| entry.file_name().to_string_lossy().ends_with(".conf"))
        .map(|entry| entry.path())
        .collect();
    more.sort();
    let paths = std::iter::once(conf.to_owned()).chain(more);
    paths.filter_map(|path| text(&path)).find_map(|text| {
        let (whole, _) = text.rsplit_once('\n')?;
        whole.split('\n').find_map(|line| {
            let setting = SETTING.captures(line)?;
            let (name, value) = (setting.get(1)?.as_str(), setting.get(2)?.as_str());
            (name == key && !value.is_empty()).then(|| value.to_owned())
        })
    })
}

/// `rootless_storage_path` of a storage.conf, in its [storage] table.
pub(crate) fn podman_value(conf: &Path) -> Option<String> {
    let text = text(conf)?;
    let mut table = String::new();
    for line in lines(&text) {
        let line = strip(line.split('#').next().unwrap_or_default());
        if line.starts_with('[') {
            line.trim_matches(['[', ']', ' ']).clone_into(&mut table);
        } else if table == "storage"
            && let Some(value) = STORAGE.captures(line).and_then(|found| found.get(1))
        {
            return Some(value.as_str().to_owned());
        }
    }
    None
}

pub(crate) fn main(arguments: &[String]) -> ExitCode {
    let words: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let value = match words.as_slice() {
        ["enroot", conf, key] => enroot_value(Path::new(conf), key),
        ["podman", conf] => podman_value(Path::new(conf)),
        _ => {
            output::say("usage: container_conf.py enroot CONF KEY | podman CONF");
            return ExitCode::from(CANNOT_RUN);
        }
    };
    let said = value
        .filter(|value| !value.is_empty())
        .map(|value| output::write(&(value + "\n")));
    match said {
        None => ExitCode::from(AT_RISK),
        Some(Ok(())) => ExitCode::from(OK),
        Some(Err(failure)) => ExitCode::from(failure.status().0),
    }
}
