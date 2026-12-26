//! What makes the package managers accept packages nobody signed.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use ct_sys::exits::Failure;
use ct_text::text::{lines, lstrip, strip, words};
use regex::Regex;

use super::ini::Ini;
use super::packages::{Statuses, query};
use super::{ends_with, listed, matches, name_of, shown};
use crate::fixed;

const APT: &str = "/etc/apt";
/// The apt.conf options that do, and those of one source in sources.list(5), each read as apt
/// reads a boolean.
const OPTIONS: [&str; 5] = [
    "APT::Get::AllowUnauthenticated",
    "Acquire::AllowInsecureRepositories",
    "Acquire::AllowWeakRepositories",
    "Acquire::AllowDowngradeToInsecureRepositories",
    "APT::Authentication::TrustCDROM",
];
const SOURCE_OPTIONS: [&str; 4] = [
    "trusted",
    "allow-insecure",
    "allow-weak",
    "allow-downgrade-to-insecure",
];
const APT_TRUE: [&str; 6] = ["yes", "true", "1", "on", "with", "enable"];
/// "Trusted: yes" of a deb822 source, and the options of a one-line one.
static FIELD: LazyLock<Regex> = LazyLock::new(|| fixed(r"(?m)^([A-Za-z-]+):[ \t]*(\S+)"));
static BRACKET: LazyLock<Regex> = LazyLock::new(|| fixed(r"^\s*deb(?:-src)?\s+\[([^\]]*)\]"));

/// A file and those of a directory beside it with one of the ends, that are files.
fn files_of(single: &str, directory: &str, ends: &[&str]) -> Vec<PathBuf> {
    let more = listed(&Path::new(APT).join(directory)).unwrap_or_default();
    let more = more
        .into_iter()
        .filter(|path| ends.iter().any(|end| ends_with(path, end)));
    let all = std::iter::once(Path::new(APT).join(single)).chain(more);
    all.filter(|path| path.is_file()).collect()
}

/// What makes apt accept unsigned or unverifiable sources, as "FILE: OPTION": an apt.conf option
/// apt reads as true, by the files that name it, and a source's own option.
pub(crate) fn apt_insecure() -> Result<Vec<String>, Failure> {
    if !Path::new(APT).is_dir() {
        return Ok(Vec::new());
    }
    let asked: Vec<(String, String)> = OPTIONS
        .iter()
        .enumerate()
        .map(|(n, option)| (format!("V{n}"), format!("{option}/b")))
        .collect();
    let mut argv = vec!["apt-config", "shell"];
    argv.extend(
        asked
            .iter()
            .flat_map(|(name, option)| [name.as_str(), option]),
    );
    let said = query(&argv, Statuses::Of(&[0]))?;
    let said: Vec<&str> = lines(&said).into_iter().map(strip).collect();
    let mut found = BTreeSet::new();
    let configs = files_of("apt.conf", "apt.conf.d", &[""]);
    for ((name, _), option) in asked.iter().zip(OPTIONS) {
        if !said.contains(&format!("{name}='true'").as_str()) {
            continue;
        }
        let last = option.rsplit("::").next().unwrap_or(option);
        let names = fixed(&format!(r"(?i)\b{}\b", regex::escape(last)));
        let named: Vec<&PathBuf> = configs
            .iter()
            .filter(|path| matches(path, &names))
            .collect();
        if named.is_empty() {
            found.insert(format!("apt.conf: {option}"));
        }
        found.extend(
            named
                .iter()
                .map(|path| format!("{}: {option}", shown(path))),
        );
    }
    for path in files_of("sources.list", "sources.list.d", &[".list", ".sources"]) {
        for option in source_options(&path) {
            found.insert(format!("{}: {option}", shown(&path)));
        }
    }
    Ok(found.into_iter().collect())
}

/// The options of a file's sources that accept what nobody signed.
fn source_options(path: &Path) -> Vec<String> {
    let text = super::head(path, usize::MAX >> 3).unwrap_or_default();
    let mut pairs: Vec<(String, String)> = Vec::new();
    if ends_with(path, ".sources") {
        for field in FIELD.captures_iter(&text) {
            let of = |place| {
                field
                    .get(place)
                    .map_or("", |own| own.as_str())
                    .to_lowercase()
            };
            pairs.push((of(1), of(2)));
        }
    } else {
        let source = |line: &&str| !lstrip(line).starts_with('#');
        for line in lines(&text).into_iter().filter(source) {
            let options = BRACKET.captures(line).and_then(|found| found.get(1));
            let options = options.map(|own| words(own.as_str())).unwrap_or_default();
            let options = options.into_iter().filter_map(|own| own.split_once('='));
            pairs.extend(options.map(|(key, value)| (key.to_lowercase(), value.to_lowercase())));
        }
    }
    let on = |(key, value): &(String, String)| {
        SOURCE_OPTIONS.contains(&key.as_str()) && APT_TRUE.contains(&value.as_str())
    };
    pairs.into_iter().filter(on).map(|(key, _)| key).collect()
}

/// dnf's main configuration, and where it reads repositories when that names no place.
const DNF: &str = "/etc/dnf/dnf.conf";
const REPOSITORIES: [&str; 3] = [
    "/etc/yum.repos.d",
    "/etc/yum/repos.d",
    "/etc/distro.repos.d",
];
/// The two signatures: the packages' own, and the metadata's, which holds each package's digest
/// (how a vendor publishes whose packages carry no signature).
const CHECKS: [&str; 2] = ["gpgcheck", "repo_gpgcheck"];

fn is_true(value: &str) -> bool {
    matches!(
        strip(value).to_lowercase().as_str(),
        "1" | "yes" | "true" | "on"
    )
}

/// The enabled repositories dnf takes unsigned packages from, as "FILE: [REPOSITORY] gpgcheck
/// off": neither signature is checked, by the repository's own word, else dnf.conf's.
pub(crate) fn dnf_insecure() -> Vec<String> {
    let path = Path::new(DNF);
    let Some(main) = Some(path).filter(|path| path.is_file()).and_then(Ini::read) else {
        return Vec::new();
    };
    let places = main
        .get("main", "reposdir")
        .filter(|places| !places.is_empty());
    let places: Vec<String> = match &places {
        Some(places) => {
            let separate = |c: char| c == ',' || ct_text::chars::is_space(c);
            let places = places.split(separate).filter(|place| !place.is_empty());
            places.map(str::to_owned).collect()
        }
        None => REPOSITORIES.map(str::to_owned).to_vec(),
    };
    let default = CHECKS.map(|check| main.get("main", check).unwrap_or_else(|| "0".to_owned()));
    let repository = |path: &PathBuf| {
        ends_with(path, ".repo") && !name_of(path).to_string_lossy().starts_with('.')
    };
    let more = places
        .iter()
        .filter_map(|place| listed(Path::new(place)))
        .flatten();
    let more = more
        .filter(repository)
        .filter_map(|path| Some((Ini::read(&path)?, path)));
    let mut files = vec![(main, path.to_owned())];
    files.extend(more);
    let mut found = Vec::new();
    for (ini, path) in &files {
        for name in ini.sections().filter(|name| *name != "main") {
            let of = |option| ini.get(name, option);
            let enabled = of("enabled").is_none_or(|own| is_true(&own));
            let checks = CHECKS.iter().zip(&default);
            let mut checks =
                checks.map(|(check, unset)| of(check).unwrap_or_else(|| unset.clone()));
            if enabled && !checks.any(|own| is_true(&own)) {
                found.push(format!("{}: [{name}] gpgcheck off", shown(path)));
            }
        }
    }
    found
}
