//! The one forced command of the cluster bot's SSH key on a host: the request's first word names
//! a service, the rest is that service's own request.
//!
//! A directory holds a file for each service a role offers the bot here, `SERVICE.json` with
//! the words to start; nothing is run through a shell. The files decide what root runs, so
//! one that is not root's, or that anybody else may write, is refused.

use std::collections::BTreeSet;
use std::ffi::OsString;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read as _};
use std::ops::RangeInclusive;
use std::os::unix::fs::{MetadataExt as _, OpenOptionsExt as _};
use std::process::ExitCode;

use ct_cli::run_main;
use ct_sys::exits::{AT_RISK, CANNOT_RUN, Failure, OK};
use ct_sys::files::Identity;
use ct_sys::{output, proc};
use ct_text::Json;
use ct_text::json::{self, Style, dumps, object};
use ct_text::text::{lines, of_file, repr, shell_words, strip};
use nix::fcntl::OFlag;

pub use crate::fault::Error;
use crate::names;

/// The request that names no service: which ones this host offers.
const OFFERS: &str = "offers";
/// The environment a service starts with: nothing of the caller's but the request.
const PATH: &str = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";
pub(crate) const REQUEST: &str = "SSH_ORIGINAL_COMMAND";
const PROGRAM: &str = "cluster-bot-serve";
const ROOT: u32 = 0;

/// The request this process was started for; None where it was started by no client.
pub(crate) fn asked() -> Option<String> {
    std::env::var_os(REQUEST).map(|request| names::text(&request))
}

fn shown(original: Option<&str>) -> String {
    original.map_or_else(|| "None".to_owned(), names::repr)
}

/// The words of a request as a shell would split them.
fn words(original: Option<&str>) -> Result<Vec<String>, Error> {
    shell_words(original.unwrap_or_default())
        .map_err(|error| Error::Refused(format!("not a request: {}: {error}", shown(original))))
}

/// A service's request as words. `arity` has each operation the bot may ask for, with how many
/// arguments it takes.
pub fn request(
    original: Option<&str>,
    arity: &[(&str, RangeInclusive<usize>)],
) -> Result<Vec<String>, Error> {
    let words = words(original)?;
    let taken = words.split_first().is_some_and(|(operation, arguments)| {
        arity
            .iter()
            .any(|(name, counts)| name == operation && counts.contains(&arguments.len()))
    });
    if taken {
        return Ok(words);
    }
    Err(Error::Refused(format!(
        "not a request this key may make: {}",
        shown(original)
    )))
}

fn is_name(word: &str) -> bool {
    let mut bytes = word.bytes();
    bytes.next().is_some_and(|first| first.is_ascii_lowercase())
        && word.len() <= 32
        && bytes.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

/// What a request starts: the service's words and the request it is given.
struct Service {
    argv: Vec<String>,
    request: String,
}

/// The service a request names. `owner` is the only user the directory and the service's file
/// may belong to.
fn resolve(directory: &str, original: &str, owner: u32) -> Result<Service, Error> {
    let words = words(Some(original))?;
    let Some((name, rest)) = words.split_first().filter(|(name, _)| is_name(name)) else {
        return Err(Error::Refused(format!(
            "not a request: {}",
            names::repr(original)
        )));
    };
    let path = joined(directory, &format!("{name}.json"));
    let not_ours = |path: &str| {
        Error::Refused(format!(
            "{path} must be root's, writable by root alone, and not a link"
        ))
    };
    let looked_at = |path: &str, kind: fn(&Metadata) -> bool| -> Result<Metadata, Error> {
        let entry = fs::symlink_metadata(names::path(path)).map_err(|error| {
            if error.kind() == io::ErrorKind::NotFound {
                Error::Refused(format!("this host offers no {}", names::repr(name)))
            } else {
                Error::at(path, error)
            }
        })?;
        if entry.uid() != owner || entry.mode() & 0o022 != 0 || !kind(&entry) {
            return Err(not_ours(path));
        }
        Ok(entry)
    };
    looked_at(directory, Metadata::is_dir)?;
    let seen = looked_at(&path, Metadata::is_file)?;
    // What is read is the file that was looked at, whatever has its name by now.
    let file = OpenOptions::new()
        .read(true)
        .custom_flags((OFlag::O_NOFOLLOW | OFlag::O_NONBLOCK).bits())
        .open(names::path(&path))
        .map_err(|error| Error::at(&path, error))?;
    let opened = file.metadata().map_err(|error| Error::at(&path, error))?;
    if Identity::from(&opened) != Identity::from(&seen) {
        return Err(not_ours(&path));
    }
    Ok(Service {
        argv: argv(&path, file)?,
        request: joined_words(rest),
    })
}

/// The words a service's file has.
fn argv(path: &str, mut file: File) -> Result<Vec<String>, Error> {
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes).map_err(Error::unnamed)?;
    let said = of_file(bytes).map_err(|error| Error::Refused(error.to_string()))?;
    let record = json::parse(&said).map_err(|error| Error::Refused(error.to_string()))?;
    let argv: Option<Vec<String>> = match record.get("argv") {
        Json::List(words) => words
            .iter()
            .map(|word| word.as_str().map(str::to_owned))
            .collect(),
        _ => None,
    };
    argv.filter(|argv| argv.first().is_some_and(|program| program.starts_with('/')))
        .ok_or_else(|| {
            Error::Refused(format!(
                "{path}: argv must be a list of words starting with an absolute path"
            ))
        })
}

/// `os.path.join` of a directory and a name.
pub(crate) fn joined(directory: &str, name: &str) -> String {
    if name.starts_with('/') || directory.is_empty() {
        name.to_owned()
    } else if directory.ends_with('/') {
        format!("{directory}{name}")
    } else {
        format!("{directory}/{name}")
    }
}

/// `shlex.join`: words a shell would split into the same ones.
fn joined_words(words: &[String]) -> String {
    let plain = |c: char| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c);
    let quoted = |word: &String| {
        if !word.is_empty() && word.chars().all(plain) {
            word.clone()
        } else {
            format!("'{}'", word.replace('\'', "'\"'\"'"))
        }
    };
    words.iter().map(quoted).collect::<Vec<_>>().join(" ")
}

/// The whole ssh command of a client that asks a host's dispatcher: no config file, only this
/// key, only the host keys the deploy pinned.
pub fn client_argv(
    host: &str,
    key: &str,
    user: &str,
    known_hosts: &str,
    request: &str,
) -> Vec<String> {
    let known_hosts = format!("UserKnownHostsFile={known_hosts}");
    let options = [
        "BatchMode=yes",
        "ConnectTimeout=10",
        "IdentitiesOnly=yes",
        "PreferredAuthentications=publickey",
        "StrictHostKeyChecking=yes",
        &known_hosts,
        "GlobalKnownHostsFile=none",
        "ControlMaster=no",
        "ControlPath=none",
        "LogLevel=ERROR",
    ];
    let mut argv = vec!["ssh", "-F", "none", "-T", "-i", key];
    argv.extend(options.iter().flat_map(|option| ["-o", option]));
    let mut argv: Vec<String> = argv.into_iter().map(str::to_owned).collect();
    argv.push(format!("{user}@{host}"));
    argv.push(request.to_owned());
    argv
}

/// The JSON object a call ([`client_argv`], or a service's own command on this host) answers for a
/// host, or why there is none.
pub fn record(call: proc::Call, host: &str, seconds: u64) -> Result<Json, String> {
    let done = match call.run() {
        Ok(done) => done,
        Err(proc::Error::Timeout(_)) => {
            return Err(format!("{host} did not answer within {seconds} s"));
        }
        Err(error) => return Err(error.to_string()),
    };
    if done.status != 0 {
        let said = lines(&done.stderr)
            .into_iter()
            .rfind(|line| !strip(line).is_empty());
        let why = said.map_or_else(
            || format!("exit {}", done.status),
            |line| strip(line).chars().take(200).collect(),
        );
        return Err(format!("{host}: {why}"));
    }
    let answer = json::parse(&done.stdout).map_err(|error| error.to_string())?;
    if answer.as_map().is_some() {
        return Ok(answer);
    }
    let said: String = strip(&done.stdout).chars().take(80).collect();
    Err(format!("{host} answered no record: {}", repr(&said)))
}

/// The services a directory offers: each file a request would start, by name.
fn offers(directory: &str, owner: u32) -> Result<Vec<String>, Error> {
    let entries = match fs::read_dir(names::path(directory)) {
        Ok(entries) => entries,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(error) => return Err(Error::at(directory, error)),
    };
    let files: BTreeSet<OsString> = entries
        .map(|entry| entry.map(|entry| entry.file_name()))
        .collect::<Result<_, _>>()
        .map_err(|error| Error::at(directory, error))?;
    let mut found = Vec::new();
    for file in &files {
        let Some(name) = file.to_str().and_then(|name| name.strip_suffix(".json")) else {
            continue;
        };
        if !is_name(name) {
            continue;
        }
        // One that a request for it would be refused is not offered.
        if resolve(directory, name, owner).is_ok() {
            found.push(name.to_owned());
        }
    }
    Ok(found)
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "every program's main is given its arguments"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    run_main(PROGRAM, || {
        let refused = |text: String| {
            output::say(&text);
            Ok(CANNOT_RUN)
        };
        let named = |services: &[String]| {
            services
                .iter()
                .all(|service| is_name(service) && service != OFFERS)
        };
        let Some((directory, only)) = arguments.split_first().filter(|(_, only)| named(only))
        else {
            return refused(format!(
                "usage: {PROGRAM} DIR [SERVICE ...]  (the request in {REQUEST})"
            ));
        };
        match serve(directory, only) {
            Ok(status) => Ok(status),
            Err(Error::Broken(why)) => {
                output::say(&format!("{PROGRAM}: {why}"));
                Ok(AT_RISK)
            }
            Err(Error::Other(failure)) => Err(failure),
            Err(error) => refused(format!("{PROGRAM}: {error}")),
        }
    })
}

/// Answers `offers`, or becomes the service the request names. With services named, the forced
/// command of a key that may use those alone, a request for any other is refused.
fn serve(directory: &str, only: &[String]) -> Result<u8, Error> {
    let original = asked().unwrap_or_default();
    let allowed = |name: &str| only.is_empty() || only.iter().any(|service| service == name);
    if strip(&original) == OFFERS {
        let mut services = offers(directory, ROOT).map_err(unexpected)?;
        services.retain(|name| allowed(name));
        let answer = object([(OFFERS, services.into())]);
        output::write(&(dumps(&answer, Style::default()) + "\n")).map_err(Error::Other)?;
        return Ok(OK);
    }
    if !only.is_empty() {
        let words = words(Some(&original))?;
        if !allowed(words.first().map_or("", String::as_str)) {
            return Err(Error::Refused(format!(
                "not a request this key may make: {}",
                names::repr(&original)
            )));
        }
    }
    let service = resolve(directory, &original, ROOT)?;
    let request = names::os(&service.request);
    let environment = [
        ("PATH", PATH.as_ref()),
        ("LANG", "C.UTF-8".as_ref()),
        (REQUEST, request.as_os_str()),
    ];
    let error = proc::become_program(&service.argv, &environment);
    let program = service.argv.first().map_or("", String::as_str);
    Err(Error::Broken(Error::at(program, error).to_string()))
}

/// A failure nobody caught, whatever it was.
fn unexpected(error: Error) -> Error {
    match error {
        Error::Other(Failure::Closed) => error,
        other => Error::Broken(other.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_service_takes_only_the_operations_and_counts_it_allows() {
        let arity = [("list", 0..=1), ("unban", 1..=1)];
        let asked = |text| request(Some(text), &arity).ok();
        assert_eq!(asked("unban 192.0.2.1").unwrap(), ["unban", "192.0.2.1"]);
        assert_eq!(asked("list").unwrap(), ["list"]);
        for bad in ["", "unban", "unban a b", "sweep", "list a b", "rm -rf /"] {
            assert!(asked(bad).is_none(), "{bad}");
        }
    }

    #[test]
    fn every_client_asks_with_the_same_ssh_command() {
        let argv = client_argv("192.0.2.9", "/k", "cluster-bot", "/kh", "bans list");
        assert_eq!(argv[..6], ["ssh", "-F", "none", "-T", "-i", "/k"]);
        assert_eq!(
            argv[argv.len() - 2..],
            ["cluster-bot@192.0.2.9", "bans list"]
        );
        assert_eq!(argv.iter().filter(|word| *word == "-o").count(), 10);
        assert!(argv.contains(&"UserKnownHostsFile=/kh".to_owned()));
    }
}
