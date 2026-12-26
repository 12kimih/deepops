//! people-renumber: a host's own accounts moved onto the roster's numbers
//! (playbooks/utilities/people-renumber.yml).
//!
//! `apply` in this order: lock the account files, refuse what cannot be told apart, close the
//! logins, end the processes of the old numbers, walk every local filesystem once, rename the directories named by a UID,
//! write the account files, open the logins again. Its record says `walking` from before the
//! first file changes until all is done, and an apply that finds it so refuses: the files are
//! then partly moved, and a second walk would move some of them twice.

mod config;
mod databases;
mod plan;
mod processes;
mod walk;

use std::fs;
use std::io;
use std::os::unix::fs::DirBuilderExt as _;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_sys::exits::{Failure, OK};
use ct_sys::files::write_atomic;
use ct_sys::{output, shares, time};
use ct_text::json::{Map, Style, dumps, object, parse};
use ct_text::{Json, number};

use config::{Config, UID};
use databases::Databases;
use plan::{Moves, Numbers};

const PATH: &str = "/etc/cluster-tools/people-renumber.json";
/// Nobody but root logs in while this is there (`pam_nologin(8)`).
const NOLOGIN: &str = "/run/nologin";
/// What a directory's name gets more while it moves, and for good one that was made ahead.
const ASIDE: &str = ".renumbering";
const KEPT: &str = ".before-renumber";
const CLOSED: &str = "Accounts are being renumbered; logins are back in a few minutes.\n";

/// Refuses to go on from an apply that stopped while it walked the files.
fn check_earlier(record: &Path) -> Result<(), Failure> {
    let path = record.join("state.json");
    let text = match fs::read_to_string(&path) {
        Ok(text) => text,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(Failure::file(path, error)),
    };
    let state =
        parse(&text).map_err(|error| Failure::CannotRun(format!("{}: {error}", path.display())))?;
    if state.get("state").as_str() == Some("walking") {
        let started = state.get("started");
        return Err(Failure::CannotRun(format!(
            "an earlier apply stopped while it walked the files (started {}): they are partly \
             renumbered; see {} before anything else",
            started
                .as_str()
                .map_or_else(|| started.repr(), str::to_owned),
            path.display()
        )));
    }
    Ok(())
}

fn save(record: &Path, state: &Map) -> Result<(), Failure> {
    let style = Style {
        indent: Some(1),
        sort_keys: true,
        ..Style::default()
    };
    let text = dumps(&Json::Map(state.clone()), style) + "\n";
    write_atomic(&record.join("state.json"), &text, 0o600)
}

/// The work itself, with the logins closed; the counts of the walk.
fn carry(
    config: &Config,
    old: &Databases,
    moves: &Moves,
    spare: Option<u32>,
) -> Result<Json, Failure> {
    let now = || Json::from(time::zoned_second(time::seconds_now()));
    let own = std::process::id();
    let mut spared = processes::ancestors(spare.unwrap_or(own));
    spared.extend(processes::ancestors(own));
    let numbers = Numbers {
        uids: moves.uid_map(),
        gids: moves.gid_map(),
    };
    processes::end(&numbers.uids, &spared)?;
    databases::keep(&config.record)?;
    let mut state = Map::new();
    state.insert("state", "walking".into());
    state.insert("started", now());
    state.insert("plan", moves.to_json());
    save(&config.record, &state)?;
    let counts = Json::List(walk::all(&numbers, config.workers)?);
    let renamed = move_uid_dirs(&config.uid_dirs, moves)?;
    state.insert("uid_dirs", Json::List(renamed));
    old.renumbered(moves).write()?;
    state.insert("state", "done".into());
    state.insert("ended", now());
    state.insert("counts", counts.clone());
    save(&config.record, &state)?;
    Ok(counts)
}

/// The directories by number that could not be renamed: each name the move would give away that
/// is there. Asked before anything changes, since they are renamed when the files are
/// renumbered already.
fn places_taken(config: &Config, moves: &Moves) -> Result<Vec<String>, Failure> {
    let templates = config.uid_dirs.iter().map(Path::new);
    shares::require(templates.filter_map(Path::parent))?;
    let there = |path: &str| fs::symlink_metadata(path).is_ok();
    let uids = moves.uids();
    let mut refused = Vec::new();
    for template in &config.uid_dirs {
        for (old, new) in &uids {
            let [path, target] = [old, new].map(|uid| template.replace(UID, &uid.to_string()));
            if !there(&path) {
                continue;
            }
            let aside = Some(path + ASIDE);
            let kept = (!uids.contains_key(new) && there(&target)).then(|| target + KEPT);
            let taken = aside.into_iter().chain(kept).filter(|path| there(path));
            refused.extend(taken.map(|path| format!("{path} is there, from an earlier time")));
        }
    }
    Ok(refused)
}

/// What moves here, and everything that refuses it.
fn survey(config: &Config, old: &Databases) -> Result<Moves, Failure> {
    let mut moves = Moves::new(config, old);
    moves.refused.extend(places_taken(config, &moves)?);
    Ok(moves)
}

fn apply(config: &Config, spare: Option<u32>) -> Result<(), Failure> {
    // Held to the end, so that nothing changes an account meanwhile and the files can be
    // written once those on the disks are renumbered.
    let _lock = databases::lock()?;
    make_directory(&config.record, 0o700)?;
    check_earlier(&config.record)?;
    let old = Databases::read()?;
    let moves = survey(config, &old)?;
    moves.show()?;
    if !moves.refused.is_empty() {
        return Err(Failure::CannotRun(moves.refused.join("; ")));
    }
    if moves.is_empty() {
        return Ok(());
    }
    let done = close_logins().and_then(|()| carry(config, &old, &moves, spare));
    // Also when a step failed: nobody, administrators included, could log in otherwise.
    let opened = open_logins();
    let counts = done?;
    opened?;
    let said = object([("changed", true.into()), ("counts", counts)]);
    output::write(&(sorted(&said) + "\n"))
}

/// JSON on one line, the keys in order.
fn sorted(value: &Json) -> String {
    let style = Style {
        sort_keys: true,
        ..Style::default()
    };
    dumps(value, style)
}

/// Makes a directory with this mode, and what leads to it as any other.
fn make_directory(path: &Path, mode: u32) -> Result<(), Failure> {
    if let Some(above) = path.parent().filter(|above| !above.exists()) {
        make_directory(above, 0o777)?;
    }
    match fs::DirBuilder::new().mode(mode).create(path) {
        Err(error) if !path.is_dir() => Err(Failure::file(path, error)),
        _ => Ok(()),
    }
}

/// What [`NOLOGIN`] says, None when there is none.
fn nologin() -> Result<Option<Vec<u8>>, Failure> {
    match fs::read(NOLOGIN) {
        Ok(said) => Ok(Some(said)),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(Failure::file(NOLOGIN, error)),
    }
}

/// Nobody but root logs in from here on. Where somebody else closed the logins theirs stays,
/// which says why and when they open again.
fn close_logins() -> Result<(), Failure> {
    if nologin()?.is_none() {
        write_atomic(Path::new(NOLOGIN), CLOSED, 0o644)?;
    }
    Ok(())
}

/// The logins open again, unless somebody else closed them.
fn open_logins() -> Result<(), Failure> {
    if nologin()?.is_some_and(|said| said == CLOSED.as_bytes()) {
        fs::remove_file(NOLOGIN).map_err(|error| Failure::file(NOLOGIN, error))?;
    }
    Ok(())
}

/// Renames each person's directory named by their number to the new number's name; `[from, to]`
/// of each rename. Every old one is set aside first, so that names that swap move once. One at
/// a new name already (made ahead for the roster's number) is kept beside it.
fn move_uid_dirs(templates: &[String], moves: &Moves) -> Result<Vec<Json>, Failure> {
    let rename =
        |from: &str, to: &str| fs::rename(from, to).map_err(|error| Failure::file(from, error));
    let there = |path: &str| fs::symlink_metadata(path).is_ok();
    let mut aside = Vec::new();
    for template in templates {
        for (old, new) in moves.uids() {
            let path = template.replace(UID, &old.to_string());
            if there(&path) {
                rename(&path, &format!("{path}{ASIDE}"))?;
                aside.push((path, template.replace(UID, &new.to_string())));
            }
        }
    }
    let mut done = Vec::new();
    for (path, target) in aside {
        if there(&target) {
            let kept = format!("{target}{KEPT}");
            rename(&target, &kept)?;
            done.push(vec![target.clone(), kept].into());
        }
        rename(&format!("{path}{ASIDE}"), &target)?;
        done.push(vec![path, target].into());
    }
    Ok(done)
}

fn is_whole(text: &str) -> bool {
    number::parse_int(text).is_some()
}

#[expect(clippy::needless_pass_by_value, reason = "every program is called so")]
pub(crate) fn main(words: Vec<String>) -> ExitCode {
    let parser = Parser::new(
        "people-renumber",
        "This host's accounts onto the roster's numbers.",
        vec![
            Arg::word("action").choices(&["plan", "apply"]),
            Arg::option(&["--config"]).default(PATH),
            Arg::option(&["--spare"])
                .checked("int", is_whole)
                .help("a process (with its ancestors) apply leaves running"),
        ],
    );
    run_main("people-renumber", || {
        let given = parser.parse(&words)?;
        let config = Config::load(given.text("config").unwrap_or(PATH))?;
        if given.text("action") == Some("plan") {
            survey(&config, &Databases::read()?)?.show()?;
        } else {
            let spare = given.text("spare").and_then(number::parse_int);
            // 0 names no process, as none given.
            let spare = spare.and_then(|pid| u32::try_from(pid).ok());
            apply(&config, spare.filter(|&pid| pid != 0))?;
        }
        Ok(OK)
    })
}
