//! The files brought from a person's folder into the shared data, each by descriptors.

use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::io;
use std::path::Path;

use ct_sys::accounts;
use ct_sys::exits::{Failure, reason};
use ct_text::text::repr;
use nix::errno::Errno;
use nix::unistd::User;

use super::manifest::{Manifest, Published, Size};
use crate::handles::{Directory, Entry, Look};
use crate::names;

/// What the writer's directories and files are for everyone: read. What is made in one keeps
/// its group.
const DIRECTORY_MODE: u32 = 0o2755;
const FILE_MODE: u32 = 0o644;
/// How many files a refusal names.
const NAMED: usize = 5;

/// The account the shared data belongs to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Writer {
    pub(crate) uid: u32,
    pub(crate) gid: u32,
}

/// Whose folder becomes which entry.
pub(crate) struct Request<'a> {
    /// The entry's place, and the hidden directory beside it.
    pub(crate) place: &'a Path,
    pub(crate) partial: &'a Path,
    pub(crate) source: &'a str,
    pub(crate) requester: &'a str,
    pub(crate) writer: Writer,
}

/// What was brought.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Adopted {
    pub(crate) files: i64,
    pub(crate) bytes: i64,
}

/// The directory at an absolute path, each step opened as itself.
fn open_steps(path: &str) -> Result<Directory, Failure> {
    let refused = |why: String| Failure::CannotRun(format!("{path}{why}"));
    if !path.starts_with('/') {
        return Err(refused(" is not an absolute path".to_owned()));
    }
    let root = Path::new("/");
    let mut open = Directory::open(root).map_err(|error| Failure::file(root, error))?;
    for part in path.split('/').filter(|part| !part.is_empty()) {
        open = open
            .below(&names::os(part))
            .map_err(|error| refused(format!(": {part}: {}", reason(&error))))?;
    }
    Ok(open)
}

fn open_above(place: &Path) -> Result<Directory, Failure> {
    let above = place.parent().unwrap_or(Path::new("/"));
    open_steps(&names::text(above.as_os_str()))
}

/// A path's directory and its last name.
fn apart(path: &str) -> (&str, &str) {
    path.rsplit_once('/').unwrap_or(("", path))
}

/// The directories below an open one, each opened as itself. Open are the one asked for last and
/// those above it, however many there are: the paths come sorted, so few are opened twice.
struct Tree {
    top: Directory,
    /// Each with its path, the one below after the one above.
    open: Vec<(String, Directory)>,
    /// Whose a missing directory is made; None where none is made.
    make: Option<Writer>,
}

impl Tree {
    fn new(top: Directory, make: Option<Writer>) -> Self {
        Tree {
            top,
            open: Vec::new(),
            make,
        }
    }

    /// The directory of a path, open until another is asked for.
    fn directory(&mut self, path: &str) -> io::Result<&Directory> {
        let above = |open: &str| {
            let rest = path.strip_prefix(open);
            rest.is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
        };
        while self.open.last().is_some_and(|(open, _)| !above(open)) {
            self.open.pop();
        }
        let mut at = self.open.last().map_or(0, |(open, _)| open.len());
        while at < path.len() {
            let from = if at == 0 { 0 } else { at + 1 };
            let rest = path.get(from..).unwrap_or_default();
            let name = rest.split_once('/').map_or(rest, |(name, _)| name);
            at = from + name.len();
            let below = self.below(self.open.last().map_or(&self.top, |(_, open)| open), name)?;
            self.open
                .push((path.get(..at).unwrap_or_default().to_owned(), below));
        }
        Ok(self.open.last().map_or(&self.top, |(_, open)| open))
    }

    /// Opens a directory of an open one, made where missing if this tree makes them.
    fn below(&self, above: &Directory, name: &str) -> io::Result<Directory> {
        let name = names::os(name);
        let Some(writer) = self.make else {
            return above.below(&name);
        };
        if let Some(made) = above.make_for(&name, writer.uid, Some(writer.gid), DIRECTORY_MODE)? {
            return Ok(made);
        }
        let below = above.below(&name)?;
        if below.own()?.owner() != writer.uid {
            // Made by a run cut short right there.
            below.give(writer.uid, Some(writer.gid), DIRECTORY_MODE)?;
        }
        Ok(below)
    }

    /// Looks at a path, never through a link.
    fn look(&mut self, path: &str) -> io::Result<Look> {
        let (up, name) = apart(path);
        let look = self.directory(up)?.look(&names::os(name))?;
        look.ok_or_else(|| Errno::ENOENT.into())
    }
}

/// The hidden directory of a tree, by the published paths.
struct Staged {
    tree: Tree,
    name: String,
}

impl Staged {
    fn new(tree: Tree, partial: &Path) -> Self {
        let name = partial.file_name().unwrap_or_default();
        let name = names::text(name);
        Staged { tree, name }
    }

    fn path(&self, path: &str) -> String {
        format!("{}/{path}", self.name)
    }

    /// The file an earlier run brought there: a plain one of the published size, of the writer
    /// or, where that run stopped right after the rename, of the requester. Nobody else can
    /// put one there.
    fn brought(&mut self, path: &str, want: &Published, owners: [u32; 2]) -> Option<Look> {
        // Where no run made it, its directory is not there either.
        let look = self.tree.look(&self.path(path)).ok()?;
        let ours = look.is_file() && owners.contains(&look.owner()) && want.size.fits(look.size);
        ours.then_some(look)
    }
}

/// Why a file is not the published one of the requester's; None where it is.
fn wrong(look: &Look, want: &Published, uid: u32, device: u64) -> Option<String> {
    if !look.is_file() {
        return Some("not a plain file".to_owned());
    }
    if !want.size.fits(look.size) {
        let size = look.size;
        return Some(match want.size {
            Size::Bytes(own) => format!("{size} bytes, published with {own}"),
            Size::Unsaid | Size::Null => format!("{size} bytes, published with None"),
        });
    }
    if look.owner() != uid {
        return Some(format!("belongs to UID {}", look.owner()));
    }
    if look.links != 1 {
        return Some(format!("has {} names (hard links)", look.links));
    }
    (look.identity.device != device).then(|| "on another filesystem".to_owned())
}

fn not_as_published(wrong: &[String], total: usize) -> Failure {
    let named: Vec<&str> = wrong.iter().take(NAMED).map(String::as_str).collect();
    Failure::CannotRun(format!(
        "{} of {total} files are not as published, nothing more was moved: {}",
        wrong.len(),
        named.join("; ")
    ))
}

/// An account by its login: nothing is anybody's where it is missing.
pub(crate) fn account_of(login: &str) -> Result<User, Failure> {
    let missing = || Failure::CannotRun(format!("no account {} on this host", repr(login)));
    accounts::by_name(login).ok_or_else(missing)
}

/// Which files are taken.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Taken {
    /// Every one of the manifest.
    All,
    /// Those the source has: a selection of a larger publication.
    Part,
}

/// The manifest of what [`adopt`] moves: the published files the source has as published (or an
/// earlier run brought), each with its size. Nothing moves; one that is not as published
/// refuses the whole.
pub(crate) fn survey(
    request: &Request<'_>,
    manifest: &Manifest,
    taken: Taken,
) -> Result<Manifest, Failure> {
    let uid = account_of(request.requester)?.uid.as_raw();
    let above = open_above(request.place)?;
    let device = above
        .own()
        .map_err(|error| Failure::File { path: None, error })?
        .identity
        .device;
    let mut source = Tree::new(open_steps(request.source)?, None);
    let mut staged = Staged::new(Tree::new(above, None), request.partial);
    let mut chosen = BTreeMap::new();
    let mut refused = Vec::new();
    for (path, want) in &manifest.files {
        let found = match staged.brought(path, want, [request.writer.uid, uid]) {
            Some(look) => Ok(look),
            None => match source.look(path) {
                Ok(look) => wrong(&look, want, uid, device).map_or(Ok(look), Err),
                Err(error) => {
                    let absent = matches!(
                        error.kind(),
                        io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
                    );
                    if taken == Taken::Part && absent {
                        continue;
                    }
                    Err(reason(&error))
                }
            },
        };
        match found {
            Ok(look) => _ = chosen.insert(path.clone(), want.of_size(look.size)),
            Err(why) => refused.push(format!("{path}: {why}")),
        }
    }
    if !refused.is_empty() {
        return Err(not_as_published(&refused, manifest.files.len()));
    }
    if chosen.is_empty() {
        return Err(Failure::CannotRun(format!(
            "{} has none of the {} published files",
            request.source,
            manifest.files.len()
        )));
    }
    Ok(manifest.of_files(chosen))
}

/// Brings one file: renamed into the hidden directory, the writer's and read-only to everyone
/// from then on, with a link to its new place left where it was.
fn take(
    source: &mut Tree,
    staged: &mut Staged,
    path: &str,
    want: &Published,
    (uid, device): (u32, u64),
    request: &Request<'_>,
) -> Result<(), Failure> {
    let (up, name) = apart(path);
    let name = names::os(name);
    let name: &OsStr = &name;
    let failed = |error: io::Error| Failure::file(name, error);
    let whole = staged.path(path);
    let from = source.directory(up).map_err(failed)?;
    let into = staged.tree.directory(apart(&whole).0).map_err(failed)?;
    let file = Entry::open_file(from, name).map_err(failed)?;
    if let Some(why) = wrong(&file.look, want, uid, device) {
        return Err(Failure::CannotRun(format!("{path}: {why}")));
    }
    if !from.rename_seen(name, into, name, &file).map_err(failed)? {
        return Err(Failure::CannotRun(format!(
            "{path}: changed while it was moved"
        )));
    }
    let writer = request.writer;
    file.hand_over(writer.uid, writer.gid, FILE_MODE)
        .map_err(|error| Failure::File { path: None, error })?;
    let place = request.place.join(names::path(path));
    from.link_for(name, &place, uid, file.look.gid)
        .map_err(|error| Failure::file(&place, error))
}

/// What [`take`] does after its rename, for a file that a run cut short brought: made the
/// writer's, and a link left where it was when nothing is there.
fn finish(
    source: &mut Tree,
    staged: &mut Staged,
    path: &str,
    owner: &User,
    request: &Request<'_>,
) -> Result<(), Failure> {
    let (up, name) = apart(path);
    let name = names::os(name);
    let name: &OsStr = &name;
    let failed = |error: io::Error| Failure::file(name, error);
    let whole = staged.path(path);
    let into = staged.tree.directory(apart(&whole).0).map_err(failed)?;
    let writer = request.writer;
    Entry::open_file(into, name)
        .map_err(failed)?
        .hand_over(writer.uid, writer.gid, FILE_MODE)
        .map_err(|error| Failure::File { path: None, error })?;
    let place = request.place.join(names::path(path));
    let there = |error: &io::Error| {
        matches!(
            error.kind(),
            io::ErrorKind::AlreadyExists | io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
        )
    };
    let from = match source.directory(up) {
        Ok(from) => from,
        Err(error) if there(&error) => return Ok(()),
        Err(error) => return Err(failed(error)),
    };
    match from.link_for(name, &place, owner.uid.as_raw(), owner.gid.as_raw()) {
        // The link, or what its owner did there since.
        Err(error) if there(&error) => Ok(()),
        linked => linked.map_err(|error| Failure::file(&place, error)),
    }
}

/// Moves the files of a surveyed manifest from the source to the entry's place, by way of the
/// hidden directory, which gets the entry's name last.
pub(crate) fn adopt(request: &Request<'_>, manifest: &Manifest) -> Result<Adopted, Failure> {
    let owner = account_of(request.requester)?;
    let uid = owner.uid.as_raw();
    let above = open_above(request.place)?;
    let bare = |error| Failure::File { path: None, error };
    let device = above.own().map_err(bare)?.identity.device;
    let mut source = Tree::new(open_steps(request.source)?, None);
    let tree = Tree::new(above, Some(request.writer));
    let mut staged = Staged::new(tree, request.partial);
    let (mut left, mut brought) = (Vec::new(), Vec::new());
    for (path, want) in &manifest.files {
        match staged.brought(path, want, [request.writer.uid, uid]) {
            Some(_) => brought.push(path),
            None => left.push((path, want)),
        }
    }
    let mut refused = Vec::new();
    for (path, want) in &left {
        let why = match source.look(path) {
            Ok(look) => wrong(&look, want, uid, device),
            Err(error) => Some(reason(&error)),
        };
        refused.extend(why.map(|why| format!("{path}: {why}")));
    }
    if !refused.is_empty() {
        return Err(not_as_published(&refused, manifest.files.len()));
    }
    for path in brought {
        finish(&mut source, &mut staged, path, &owner, request)?;
    }
    for (path, want) in left {
        take(&mut source, &mut staged, path, want, (uid, device), request)?;
    }
    let partial = request.partial.file_name().unwrap_or_default();
    let place = request.place.file_name().unwrap_or_default();
    let failed = |error| Failure::file(partial, error);
    let above = staged.tree.directory("").map_err(failed)?;
    above.rename(partial, above, place).map_err(failed)?;
    // Before the ledger, which is synced, says so; the renames before it go with it.
    above.sync().map_err(failed)?;
    Ok(Adopted {
        files: i64::try_from(manifest.files.len()).unwrap_or(i64::MAX),
        bytes: manifest.bytes(),
    })
}
