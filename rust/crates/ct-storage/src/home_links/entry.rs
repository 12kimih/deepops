//! One entry of one person's home: what it is found to be, and the move made as the person.

use std::ffi::OsStr;
use std::fs;
use std::io;
use std::ops::ControlFlow;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_sys::exits::{Failure, numbered};
use ct_sys::mounts::Table;
use ct_sys::proc::{Call, Error as CallError};
use ct_text::Json;
use ct_text::number::float;
use ct_text::text::repr;
use ct_walk::walk;
use nix::errno::Errno;
use nix::sys::statvfs::statvfs;

use super::processes::{Used, users};
use super::{Config, State};
use crate::fault;
use crate::handles::{self, Directory};

const OLD: &str = ".home-links-old";
const SETPRIV: &str = "/usr/bin/setpriv";
/// One entry's copy, at most.
const TIMEOUT: Duration = Duration::from_hours(6);
/// What `st_blocks` counts in, whatever the filesystem's own blocks are.
const BLOCK: u64 = 512;
/// Run as the person: makes the entry's directory in the root and links to it, or moves the
/// entry there (copy, swap, catch up, remove), or finishes a move cut short. Nothing is removed
/// before what replaces it is in place.
const SCRIPT: &str = r#"
set -eu
src=$1 dst=$2 old=$1.home-links-old tmp=$2.home-links-new was=$2.home-links-was
# What the destination held, set aside by a swap that was cut short: it goes back, or into
# what took its place.
back() {
  if [ -d "$was" ] && [ ! -L "$was" ]; then
    if [ -e "$dst" ]; then
      cp -a -u -T -- "$was" "$dst"
      rm -rf -- "$was"
    else
      mv -T -- "$was" "$dst"
    fi
  fi
}
case $3 in
make)
  back
  mkdir -p -- "$dst"
  if [ ! -L "$src" ]; then ln -s -- "$dst" "$src"; fi
  ;;
move)
  if [ ! -e "$old" ] && [ ! -L "$old" ]; then
    back
    rm -rf -- "$tmp"
    cp -a -T -- "$src" "$tmp"
    if [ -d "$dst" ] && [ ! -L "$dst" ]; then
      cp -a -u -T -- "$dst" "$tmp"
      mv -T -- "$dst" "$was"
    fi
    mv -T -- "$tmp" "$dst"
    mv -T -- "$src" "$old"
  fi
  if [ ! -L "$src" ]; then ln -s -- "$dst" "$src"; fi
  cp -a -u -T -- "$old" "$dst"
  rm -rf -- "$was"
  rm -rf -- "$old"
  ;;
esac
"#;

/// The bytes the tree takes on its disk, on its filesystem only, links not followed.
fn size(path: &Path) -> Result<u64, Failure> {
    let own = fs::symlink_metadata(path).map_err(|error| Failure::file(path, error))?;
    let mut total = own.blocks() * BLOCK;
    let mut unbounded = u64::MAX;
    walk(path, own.dev(), &[], &mut unbounded, |_, entry| {
        total += entry.blocks() * BLOCK;
        ControlFlow::Continue(())
    });
    Ok(total)
}

/// Whether the filesystem takes so many bytes more and keeps the reserve of it free.
fn has_room(path: &Path, need: u64, reserve: f64) -> Result<bool, Failure> {
    let disk = statvfs(path).map_err(|error| Failure::file(path, error.into()))?;
    let number = |n: u64| i64::try_from(n).unwrap_or(i64::MAX);
    let fragment = number(disk.fragment_size());
    let left = number(disk.blocks_available()).saturating_mul(fragment) - number(need);
    Ok(float(left) >= reserve * float(number(disk.blocks())) * float(fragment))
}

fn owned_by(path: &Path, uid: u32) -> Result<Option<bool>, Failure> {
    handles::owned_by(path, uid).map_err(|error| Failure::file(path, error))
}

/// One entry of one person's home.
pub(super) struct Entry<'a> {
    pub(super) config: &'a Config,
    pub(super) login: &'a str,
    pub(super) uid: u32,
    /// The entry in the home, and its place in the root.
    pub(super) source: PathBuf,
    pub(super) place: PathBuf,
}

impl Entry<'_> {
    /// What a run does with it, and why in words.
    pub(super) fn judge(&self, used: &[Used], mounts: &Table) -> Result<(State, String), Failure> {
        let (source, place, login) = (&self.source, &self.place, self.login);
        let there = |path: &Path| handles::look(path).is_ok_and(|look| look.is_some());
        let own = |path: &Path| Ok::<_, Failure>(owned_by(path, self.uid)? == Some(true));
        let quiet = |state| Ok((state, String::new()));
        let not_theirs = |path: &Path| {
            let why = format!("{} is not {login}'s own directory", path.display());
            Ok((State::Conflict, why))
        };
        let personal = self.config.root.join(login);
        if owned_by(&personal, self.uid)? == Some(false) {
            return not_theirs(&personal);
        }
        let mut old = source.clone().into_os_string();
        old.push(OLD);
        let old = PathBuf::from(old);
        if there(&old) {
            let busy = users(&mounts.lands(&old), used);
            return Ok(if busy.is_empty() {
                (State::Moved, "a move cut short is finished".to_owned())
            } else {
                (
                    State::Waiting,
                    format!("used by {}", Json::from(busy).repr()),
                )
            });
        }
        let Some(look) = handles::look(source).unwrap_or_default() else {
            if there(place) && !own(place)? {
                return not_theirs(place);
            }
            return quiet(State::Made);
        };
        if look.is_link() {
            // It may lead to a share that is gone.
            if mounts.lands(source) != mounts.lands(place) {
                let to = fs::read_link(source).map_err(|error| Failure::file(source, error))?;
                return Ok((State::Conflict, format!("a link to {}", to.display())));
            }
            if own(place)? {
                return quiet(State::Linked);
            }
            return Ok((State::Made, "the link's directory is made".to_owned()));
        }
        if !look.is_directory() {
            return Ok((State::Conflict, "not a directory".to_owned()));
        }
        if there(place) && !own(place)? {
            return not_theirs(place);
        }
        let busy = users(&mounts.lands(source), used);
        if !busy.is_empty() {
            let why = format!("used by {}", Json::from(busy).repr());
            return Ok((State::Waiting, why));
        }
        let need = size(source)?;
        let fits = has_room(&self.config.root, need, self.config.reserve)?;
        let state = if fits { State::Moved } else { State::NoRoom };
        Ok((state, format!("{need} bytes")))
    }

    /// Makes or moves it as the person: their number, group and groups. The error is what a
    /// person reads of it.
    pub(super) fn act(&self, state: State, gid: u32) -> Result<(), String> {
        make_personal(&self.config.root, self.login, self.uid, gid)?;
        let action = if state == State::Made { "make" } else { "move" };
        let (source, place) = (self.source.to_string_lossy(), self.place.to_string_lossy());
        let (uid, gid) = (format!("--reuid={}", self.uid), format!("--regid={gid}"));
        let argv = [
            SETPRIV,
            &uid,
            &gid,
            "--init-groups",
            "--reset-env",
            "/bin/sh",
            "-c",
            SCRIPT,
            "home-links",
            &source,
            &place,
            action,
        ];
        let done = Call::new(argv, TIMEOUT).run();
        let argv = argv.map(str::to_owned).to_vec();
        let error = match done {
            Ok(done) if done.status == 0 => return Ok(()),
            Ok(done) if !done.stderr.is_empty() => return Err(done.stderr),
            Ok(done) => fault::Error::Command {
                argv,
                status: done.status,
            },
            Err(CallError::Timeout(limit)) => fault::Error::Timeout {
                argv,
                seconds: limit.as_secs(),
            },
            Err(CallError::NotFound(program)) => {
                fault::Error::at(&program, nix::errno::Errno::ENOENT)
            }
            Err(CallError::NotStarted { program, error }) => fault::Error::at(&program, error),
            Err(error @ CallError::Stopped) => return Err(error.to_string()),
        };
        Err(error.to_string())
    }
}

/// Makes ROOT/LOGIN the person's own where it is missing.
fn make_personal(root: &Path, login: &str, uid: u32, gid: u32) -> Result<(), String> {
    let name = OsStr::new(login);
    let made = || -> io::Result<()> {
        let root = Directory::reach(root)?;
        root.make_for(name, uid, Some(gid), 0o700).map(drop)
    };
    made().map_err(|error| {
        format!(
            "{}: {}",
            match error.raw_os_error() {
                Some(_) => numbered(&error),
                None => format!("[Errno {}] {error}", Errno::ESTALE as i32),
            },
            repr(&root.join(login).to_string_lossy())
        )
    })
}
