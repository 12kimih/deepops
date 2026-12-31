//! A password changed on the account source is the directory's at once.
//!
//! While people's passwords come from the directory server's own /etc/shadow, this alone copies
//! each hash into the directory: a deploy runs it, and a path unit whenever the file changes, so
//! whoever asks the directory takes the new password at once. Each login of the config that the
//! file and the directory both hold gets the file's hash, none where it is locked there; the
//! others keep what the directory has.
//!
//! The directory takes any password root writes for a new one its owner has to change at the next
//! login (its policy's must-change). These are the people's own, so that mark goes right after
//! each: `reset_mark` names the attribute it is.
//!
//! Hashes go to ldapmodify on its standard input and are never printed or an argument.

use std::collections::HashMap;
use std::fmt;
use std::fs;
use std::io;
use std::process::ExitCode;
use std::time::Duration;

use ct_site::config::{Error as ConfigError, Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, OK};
use ct_sys::output;
use ct_sys::proc::{Call, Failed, How};
use ct_text::Json;
use ct_text::text::{NotUtf8, lines, of_file, partition, strip};

use crate::base64;
use crate::ended::{UNPLANNED, class, unplanned};

const NAME: &str = "directory-shadow-mirror";
const USAGE: &str = "    directory-shadow-mirror CONFIG.json";
const SHADOW: &str = "/etc/shadow";
/// How long one LDAP command may take over the local socket.
const TIMEOUT: Duration = Duration::from_secs(60);
/// What would end a login's part of a name in the directory, or of a line.
const NO_LOGIN: &str = " ,=+\"\\<>;#\n:";

struct Config {
    uri: String,
    suffix: String,
    /// The people whose password is the file's.
    logins: Vec<String>,
    /// The attribute that asks for a new password ("" for none).
    mark: String,
}

impl Config {
    fn load(path: &str) -> Result<Self, ConfigError> {
        let keys = [
            ("uri", Kind::Text),
            ("suffix", Kind::Text),
            ("logins", Kind::List),
        ];
        let config = Json::Map(require(
            path,
            Keys {
                needed: &keys,
                optional: &[("reset_mark", Kind::Text)],
                ..Keys::default()
            },
        )?);
        let unset = ["uri", "suffix"]
            .into_iter()
            .filter(|key| config.get(key).text().is_empty())
            .map(|key| format!("{key} is not set"));
        let listed = config.get("logins").items();
        let wrong = listed
            .iter()
            .filter(|login| {
                login.text().is_empty() || login.text().contains(|c| NO_LOGIN.contains(c))
            })
            .map(|login| format!("not a login: {}", login.repr()));
        let problems: Vec<String> = unset.chain(wrong).collect();
        if !problems.is_empty() {
            return Err(ConfigError::Wrong {
                path: path.to_owned(),
                what: problems.join("; "),
            });
        }
        Ok(Config {
            uri: config.get("uri").text().to_owned(),
            suffix: config.get("suffix").text().to_owned(),
            logins: listed.iter().map(|login| login.text().to_owned()).collect(),
            mark: config.get("reset_mark").text().to_owned(),
        })
    }
}

/// A userPassword of the directory. Its value is never shown.
#[derive(Clone, PartialEq, Eq)]
struct Password(String);

impl fmt::Debug for Password {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Password([redacted])")
    }
}

impl Password {
    /// That of a shadow(5) field: its crypt(3) hash, None for one no bind can verify (locked,
    /// disabled, empty).
    fn of_field(field: &str) -> Option<Self> {
        field
            .starts_with('$')
            .then(|| Password(format!("{{CRYPT}}{field}")))
    }
}

/// Each login of a shadow(5) text with its password, None where it has none.
fn shadow_passwords(text: &str) -> HashMap<&str, Option<Password>> {
    lines(text)
        .into_iter()
        .filter_map(|line| line.split_once(':'))
        .map(|(login, rest)| (login, Password::of_field(partition(rest, ":").0)))
        .collect()
}

/// The passwords of the people in an LDIF text (unwrapped, uid and userPassword).
fn directory_passwords(ldif: &str) -> Result<HashMap<String, Vec<Password>>, base64::Error> {
    let mut found = HashMap::new();
    let (mut login, mut passwords) = (String::new(), Vec::new());
    for line in lines(ldif).into_iter().chain([""]) {
        if line.is_empty() {
            let (login, passwords) = (std::mem::take(&mut login), std::mem::take(&mut passwords));
            if !login.is_empty() {
                found.insert(login, passwords);
            }
            continue;
        }
        let (name, value) = partition(line, ":");
        let value = match value.strip_prefix(':') {
            Some(digits) => String::from_utf8_lossy(&base64::decoded(digits)?).into_owned(),
            None => value.to_owned(),
        };
        match name.to_lowercase().as_str() {
            "uid" => strip(&value).clone_into(&mut login),
            "userpassword" => passwords.push(Password(strip(&value).to_owned())),
            _ => {}
        }
    }
    Ok(found)
}

/// A login whose password in the directory is not the file's, and what the file has.
type Change<'a> = (&'a str, Option<&'a Password>);

/// What to change of the logins; one the file or the directory lacks is left as it is.
fn changes<'a>(
    logins: &'a [String],
    source: &'a HashMap<&str, Option<Password>>,
    have: &HashMap<String, Vec<Password>>,
) -> Vec<Change<'a>> {
    let mut logins: Vec<&str> = logins.iter().map(String::as_str).collect();
    logins.sort_unstable();
    logins
        .into_iter()
        .filter_map(|login| {
            let (wanted, there) = (source.get(login)?.as_ref(), have.get(login)?);
            let same = there.iter().eq(wanted);
            (!same).then_some((login, wanted))
        })
        .collect()
}

/// The ldapmodify input of the changes; a replace with no value removes it.
fn ldif(changes: &[Change<'_>], suffix: &str, mark: &str) -> String {
    let mut out = Vec::new();
    for (login, password) in changes {
        out.push(format!("dn: uid={login},ou=people,{suffix}"));
        out.push("changetype: modify".to_owned());
        out.push("replace: userPassword".to_owned());
        if let Some(Password(password)) = password {
            let password = base64::encoded(password.as_bytes());
            out.push(format!("userPassword:: {password}"));
        }
        out.extend(["-".to_owned(), String::new()]);
        // A change of its own: the server sets the mark with the password's.
        if password.is_some() && !mark.is_empty() {
            out.push(format!("dn: uid={login},ou=people,{suffix}"));
            out.push("changetype: modify".to_owned());
            out.push(format!("replace: {mark}"));
            out.extend(["-".to_owned(), String::new()]);
        }
    }
    out.join("\n")
}

/// Why the passwords were not mirrored, said without a word of what a command read or wrote.
#[derive(Debug, thiserror::Error)]
enum Error {
    #[error("{program}: {}", ending(how))]
    Command { program: String, how: How },
    #[error("{SHADOW}: {}", class(.0))]
    Shadow(#[source] io::Error),
    #[error(transparent)]
    Answer(#[from] base64::Error),
    #[error(transparent)]
    Text(#[from] NotUtf8),
}

fn ending(how: &How) -> String {
    match how {
        How::Ended(raw) => format!("exit {}", raw.status),
        How::Timeout(_) => "TimeoutExpired".to_owned(),
        How::NotStarted(error) => class(error).to_owned(),
        How::Stopped => "interrupted".to_owned(),
    }
}

impl From<Failed> for Error {
    fn from(failed: Failed) -> Self {
        Error::Command {
            program: failed.argv.into_iter().next().unwrap_or_default(),
            how: failed.how,
        }
    }
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "the binary hands each program its words"
)]
pub(crate) fn main(arguments: Vec<String>) -> ExitCode {
    let [path] = arguments.as_slice() else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    let config = match Config::load(path) {
        Ok(config) => config,
        Err(error) => {
            output::say(&format!("{NAME}: {error}"));
            return ExitCode::from(CANNOT_RUN);
        }
    };
    let done = match mirror(&config) {
        Ok(said) => said,
        Err(error) => return ExitCode::from(unplanned(NAME, &error.to_string()).status().0),
    };
    let said = done.iter().try_for_each(|(login, what)| {
        output::write(&format!("{login}: {what} in the directory\n"))
    });
    // The directory has them all the same where nobody hears of it.
    ExitCode::from(said.map_or(UNPLANNED, |()| OK))
}

/// Gives the directory what the file has; each login changed, with what became of it.
fn mirror(config: &Config) -> Result<Vec<(String, &'static str)>, Error> {
    let people = format!("ou=people,{}", config.suffix);
    let search = [
        "ldapsearch",
        "-LLL",
        "-o",
        "ldif-wrap=no",
        "-Q",
        "-Y",
        "EXTERNAL",
        "-H",
        &config.uri,
        "-s",
        "one",
        "-b",
        &people,
        "(uid=*)",
        "uid",
        "userPassword",
    ];
    let found = Call::new(search, TIMEOUT).check()?.text().stdout;
    let shadow = of_file(fs::read(SHADOW).map_err(Error::Shadow)?)?;
    let (source, have) = (shadow_passwords(&shadow), directory_passwords(&found)?);
    let changes = changes(&config.logins, &source, &have);
    if !changes.is_empty() {
        let modify = ["ldapmodify", "-Q", "-Y", "EXTERNAL", "-H", &config.uri];
        Call::new(modify, TIMEOUT)
            .input(ldif(&changes, &config.suffix, &config.mark))
            .check()?;
    }
    let what = |password: Option<&Password>| match password {
        Some(_) => "the password set",
        None => "no password",
    };
    Ok(changes
        .into_iter()
        .map(|(login, password)| (login.to_owned(), what(password)))
        .collect())
}
