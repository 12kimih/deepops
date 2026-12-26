//! A tar archive of directories a live daemon keeps rewriting, compressed as it is written.
//!
//! The format is POSIX's pax: each entry has a ustar header, and what does not fit in it (a long
//! name or one past ASCII, a time with a fraction) in an extended one before it. The times are
//! kept to the fraction Python's tarfile keeps, which wrote the archives before.

use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::fs::{self, File, Metadata};
use std::io::{self, BufWriter, Read as _, Write};
use std::os::fd::{AsFd as _, BorrowedFd};
use std::os::unix::ffi::{OsStrExt as _, OsStringExt as _};
use std::os::unix::fs::{FileTypeExt as _, MetadataExt as _};
use std::path::Path;

use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::number::float_repr;
use flate2::{Compression, GzBuilder, write::GzEncoder};
use nix::dir::Dir;
use nix::errno::Errno;
use nix::fcntl::{AT_FDCWD, OFlag, openat, readlinkat};
use nix::sys::stat::{Mode, major, minor};
use nix::unistd::{Gid, Group, Uid, User};

use super::Error;

/// How a directory below the root is opened: never through a link.
const BELOW: OFlag = OFlag::O_RDONLY
    .union(OFlag::O_DIRECTORY)
    .union(OFlag::O_NOFOLLOW)
    .union(OFlag::O_CLOEXEC);
const BLOCK: usize = 512;
/// The archive's length is a multiple of this, as tar's own are.
const RECORD: u64 = 10240;
/// The longest name, and link's target, a ustar header holds.
const NAME: usize = 100;
/// The longest account's or group's name it holds.
const OWNER: usize = 32;
/// The mark of gzip's header for a system that is not told.
const ANY_SYSTEM: u8 = 255;

/// What an entry is, as the header writes it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    File,
    /// Another name of a file already in the archive.
    Link,
    Symlink,
    Character,
    Block,
    Directory,
    Fifo,
    /// The extended header of the entry after it.
    Extended,
}

impl Kind {
    fn flag(self) -> u8 {
        match self {
            Kind::File => b'0',
            Kind::Link => b'1',
            Kind::Symlink => b'2',
            Kind::Character => b'3',
            Kind::Block => b'4',
            Kind::Directory => b'5',
            Kind::Fifo => b'6',
            Kind::Extended => b'x',
        }
    }
}

/// An entry's header before it is written.
#[derive(Debug, Clone)]
struct Entry {
    name: Vec<u8>,
    kind: Kind,
    target: Vec<u8>,
    mode: u32,
    uid: u32,
    gid: u32,
    size: u64,
    modified: f64,
    user: String,
    group: String,
    device: (u64, u64),
}

pub(crate) struct Archive {
    out: BufWriter<GzEncoder<File>>,
    written: u64,
    /// The name each file with several is in the archive by, for the others to point at.
    names: HashMap<(u64, u64), Vec<u8>>,
    users: HashMap<u32, String>,
    groups: HashMap<u32, String>,
}

impl Archive {
    /// A new archive at a path that ends in .gz.
    pub(crate) fn create(path: &Path) -> Result<Self, Error> {
        let file = File::create(path).map_err(|error| Error::file(path, error))?;
        let name = path.file_stem().unwrap_or_default().as_bytes();
        Ok(Archive {
            out: BufWriter::new(packed_into(file, Some(name))),
            written: 0,
            names: HashMap::new(),
            users: HashMap::new(),
            groups: HashMap::new(),
        })
    }

    /// Adds a directory with all below it, under its own name. slurmctld replaces its state
    /// files by rename, so a file listed a moment ago may be gone; it is skipped, as GNU tar
    /// does, and its replacement is either archived or the next run's. One replaced a moment later
    /// is archived as it was opened. A directory that cannot be read fails the archive: a backup
    /// that lacks one and says it is whole is none.
    pub(crate) fn add_tree(&mut self, root: &Path) -> Result<(), Error> {
        let failed = |error| Error::file(root, error);
        let name = root.file_name().unwrap_or_default().as_bytes().to_vec();
        self.add(AT_FDCWD, root.as_os_str(), &name)?;
        // The root itself may be a link, the administrator's; none below it is followed. Its whole
        // path is: a source has been asked for its answer by now.
        let real = fs::canonicalize(root).map_err(failed)?;
        let directory =
            Dir::open(&real, BELOW, Mode::empty()).map_err(|code| failed(code.into()))?;
        self.add_below(directory, &name)
    }

    fn add_below(&mut self, mut directory: Dir, name: &[u8]) -> Result<(), Error> {
        let listing = directory.iter().map(|entry| {
            let entry = entry.map_err(|code| unnamed(code.into()))?;
            Ok(entry.file_name().to_bytes().to_vec())
        });
        let mut listing = listing.collect::<Result<Vec<_>, Error>>()?;
        listing.retain(|entry| entry != b"." && entry != b"..");
        let mut below = listing.clone();
        below.sort_by_cached_key(|name| points(name));
        for entry in &below {
            unless_gone(self.add(
                directory.as_fd(),
                OsStr::from_bytes(entry),
                &joined(name, entry),
            ))?;
        }
        // Its directories in the order the file system lists them.
        for entry in &listing {
            let place = OsStr::from_bytes(entry);
            match Dir::openat(directory.as_fd(), place, BELOW, Mode::empty()) {
                Ok(inside) => self.add_below(inside, &joined(name, entry))?,
                // No directory, or none any more.
                Err(Errno::ENOTDIR | Errno::ELOOP | Errno::ENOENT) => {}
                Err(code) => return Err(Error::file(Path::new(place), code.into())),
            }
        }
        Ok(())
    }

    /// Adds one entry of an open directory: opened first, never through a link, and then
    /// described and read from that one descriptor. Described by its path, a state file that
    /// slurmctld replaced before it was opened was cut to the size of the one before. An error
    /// leaves nothing of it in the archive, unless the file was cut short while it was read.
    fn add(&mut self, directory: BorrowedFd<'_>, place: &OsStr, name: &[u8]) -> Result<(), Error> {
        let failed = |error| Error::file(Path::new(place), error);
        let opened = |how| {
            openat(
                directory,
                place,
                how | OFlag::O_NOFOLLOW | OFlag::O_CLOEXEC,
                Mode::empty(),
            )
        };
        let file = match opened(OFlag::O_RDONLY | OFlag::O_NONBLOCK) {
            // A link, a socket: they hold no bytes.
            Err(Errno::ELOOP | Errno::ENXIO) => opened(OFlag::O_PATH),
            opened => opened,
        };
        let file = File::from(file.map_err(|code| failed(code.into()))?);
        let found = file.metadata().map_err(failed)?;
        let target = || readlinkat(directory, place).map_err(io::Error::from);
        let Some(mut entry) = self.entry(target, name, &found).map_err(failed)? else {
            return Ok(());
        };
        if entry.kind != Kind::File {
            if entry.kind == Kind::Directory {
                entry.name.push(b'/');
            }
            return self.write(&entry.headers());
        }
        self.write(&entry.headers())?;
        // What the daemon appended since is not in the header's size, and stays out.
        let copied = io::copy(&mut file.take(entry.size), &mut self.out).map_err(unnamed)?;
        self.written += copied;
        if copied < entry.size {
            return Err(Error::Said("unexpected end of data".to_owned()));
        }
        self.pad(BLOCK_BYTES)
    }

    /// The header of an entry; None for a socket, which no archive holds.
    fn entry(
        &mut self,
        link: impl Fn() -> io::Result<OsString>,
        name: &[u8],
        found: &Metadata,
    ) -> io::Result<Option<Entry>> {
        let (kind, mut target) = (found.file_type(), Vec::new());
        let inode = (found.ino(), found.dev());
        let kind = if kind.is_file() {
            match self.names.get(&inode).filter(|_| found.nlink() > 1) {
                Some(first) if first != name => {
                    target.clone_from(first);
                    Kind::Link
                }
                _ => {
                    self.names.insert(inode, name.to_vec());
                    Kind::File
                }
            }
        } else if kind.is_dir() {
            Kind::Directory
        } else if kind.is_fifo() {
            Kind::Fifo
        } else if kind.is_symlink() {
            target = link()?.into_vec();
            Kind::Symlink
        } else if kind.is_char_device() {
            Kind::Character
        } else if kind.is_block_device() {
            Kind::Block
        } else {
            return Ok(None);
        };
        let (uid, gid) = (found.uid(), found.gid());
        let user = || User::from_uid(Uid::from_raw(uid)).ok().flatten();
        let group = || Group::from_gid(Gid::from_raw(gid)).ok().flatten();
        let named = self.users.entry(uid);
        let user = named.or_insert_with(|| user().map(|user| user.name).unwrap_or_default());
        let named = self.groups.entry(gid);
        let group = named.or_insert_with(|| group().map(|group| group.name).unwrap_or_default());
        Ok(Some(Entry {
            name: name.to_vec(),
            kind,
            target,
            mode: found.mode(),
            uid,
            gid,
            size: if kind == Kind::File { found.len() } else { 0 },
            modified: ct_text::number::float(found.mtime())
                + 1e-9 * ct_text::number::float(found.mtime_nsec()),
            user: user.clone(),
            group: group.clone(),
            device: (major(found.rdev()), minor(found.rdev())),
        }))
    }

    fn write(&mut self, bytes: &[u8]) -> Result<(), Error> {
        self.out.write_all(bytes).map_err(unnamed)?;
        self.written += u64::try_from(bytes.len()).unwrap_or(0);
        Ok(())
    }

    /// Fills up with zeros to a multiple of so many bytes.
    fn pad(&mut self, multiple: u64) -> Result<(), Error> {
        let missing = self.written.next_multiple_of(multiple) - self.written;
        self.write(&vec![0; usize::try_from(missing).unwrap_or(0)])
    }

    /// Ends the archive; without this it is not one.
    pub(crate) fn finish(mut self) -> Result<(), Error> {
        self.write(&[0; 2 * BLOCK])?;
        self.pad(RECORD)?;
        self.out
            .into_inner()
            .map_err(io::IntoInnerError::into_error)
            .and_then(GzEncoder::finish)
            .map(|_| ())
            .map_err(unnamed)
    }
}

/// Begins a gzip file of now, the name of what it holds in its header where one is given.
pub(crate) fn packed_into(file: File, name: Option<&[u8]>) -> GzEncoder<File> {
    // The header has 32 bits for the time.
    let now = u32::try_from(time::seconds_now()).unwrap_or(0);
    let header = GzBuilder::new().mtime(now).operating_system(ANY_SYSTEM);
    let header = match name {
        Some(name) => header.filename(name),
        None => header,
    };
    header.write(file, Compression::best())
}

/// [`BLOCK`] as a count of bytes written.
const BLOCK_BYTES: u64 = 512;

/// Whatever was not there any more is passed over.
fn unless_gone(added: Result<(), Error>) -> Result<(), Error> {
    match added {
        Err(Error::File(Failure::File { error, .. }))
            if error.kind() == io::ErrorKind::NotFound =>
        {
            Ok(())
        }
        added => added,
    }
}

/// A failure to write, or to read on: the system names no file with it.
fn unnamed(error: io::Error) -> Error {
    Error::File(Failure::File { path: None, error })
}

fn joined(directory: &[u8], name: &[u8]) -> Vec<u8> {
    [directory, b"/", name].concat()
}

/// The characters of a name in Python's order: a byte that is of no UTF-8 stands after the
/// surrogate it is read as.
fn points(name: &[u8]) -> Vec<u32> {
    name.utf8_chunks()
        .flat_map(|chunk| {
            let valid = chunk.valid().chars().map(u32::from);
            valid.chain(chunk.invalid().iter().map(|&byte| 0xdc00 + u32::from(byte)))
        })
        .collect()
}

impl Entry {
    /// The blocks of its headers: the extended one where something needs it, and its own.
    fn headers(&self) -> Vec<u8> {
        let mut records: Vec<(&str, Vec<u8>)> = Vec::new();
        for (key, text, most) in [
            ("path", self.name.as_slice(), NAME),
            ("linkpath", &self.target, NAME),
            ("uname", self.user.as_bytes(), OWNER),
            ("gname", self.group.as_bytes(), OWNER),
        ] {
            if !text.is_ascii() || text.len() > most {
                records.push((key, text.to_vec()));
            }
        }
        let mut plain = self.clone();
        // Seven octal digits, and eleven.
        for (key, id) in [("uid", &mut plain.uid), ("gid", &mut plain.gid)] {
            if *id >= 1 << 21 {
                records.push((key, id.to_string().into_bytes()));
                *id = 0;
            }
        }
        if plain.size >= 1 << 33 {
            records.push(("size", plain.size.to_string().into_bytes()));
            plain.size = 0;
        }
        records.push(("mtime", float_repr(self.modified).into_bytes()));
        let records = extended(&records);
        let head = Entry {
            name: b"././@PaxHeader".to_vec(),
            kind: Kind::Extended,
            size: u64::try_from(records.len()).unwrap_or(0),
            ..Entry::blank()
        };
        let mut blocks = head.block().to_vec();
        blocks.extend(&records);
        blocks.resize(blocks.len().next_multiple_of(BLOCK), 0);
        blocks.extend(plain.block());
        blocks
    }

    fn blank() -> Self {
        Entry {
            name: Vec::new(),
            kind: Kind::File,
            target: Vec::new(),
            mode: 0,
            uid: 0,
            gid: 0,
            size: 0,
            modified: 0.0,
            user: String::new(),
            group: String::new(),
            device: (0, 0),
        }
    }

    /// Its ustar header.
    fn block(&self) -> [u8; BLOCK] {
        let seconds = u64::try_from(ct_text::number::round(self.modified))
            .ok()
            .filter(|&seconds| seconds < 1 << 33)
            .unwrap_or(0);
        let device = |number: u64| match self.kind {
            Kind::Character | Kind::Block => octal(number, 7),
            _ => vec![0; 8],
        };
        let fields = [
            field(&self.name, NAME),
            octal((self.mode & 0o7777).into(), 7),
            octal(self.uid.into(), 7),
            octal(self.gid.into(), 7),
            octal(self.size, 11),
            octal(seconds, 11),
            // The checksum's own place counts as blanks.
            vec![b' '; 8],
            vec![self.kind.flag()],
            field(&self.target, NAME),
            b"ustar\x0000".to_vec(),
            field(self.user.as_bytes(), OWNER),
            field(self.group.as_bytes(), OWNER),
            device(self.device.0),
            device(self.device.1),
        ];
        let mut block = [0; BLOCK];
        for (place, byte) in block.iter_mut().zip(fields.into_iter().flatten()) {
            *place = byte;
        }
        let sum: u64 = block.iter().map(|&byte| u64::from(byte)).sum();
        let sum = octal(sum, 6);
        for (place, byte) in block.iter_mut().skip(CHECKSUM).zip(sum) {
            *place = byte;
        }
        block
    }
}

/// Where the checksum stands in a header.
const CHECKSUM: usize = 148;

/// A text in a field of so many bytes, a character past ASCII as "?".
fn field(text: &[u8], width: usize) -> Vec<u8> {
    let mut out: Vec<u8> = points(text)
        .into_iter()
        .map(|point| {
            u8::try_from(point)
                .ok()
                .filter(u8::is_ascii)
                .unwrap_or(b'?')
        })
        .collect();
    out.resize(width, 0);
    out
}

/// A number in so many octal digits and a zero byte.
fn octal(number: u64, digits: usize) -> Vec<u8> {
    let mut out = format!("{number:0digits$o}").into_bytes();
    out.push(0);
    out
}

/// The records of an extended header: "LENGTH KEY=VALUE\n", the length its own digits too.
fn extended(records: &[(&str, Vec<u8>)]) -> Vec<u8> {
    let mut out = Vec::new();
    if records
        .iter()
        .any(|(_, value)| std::str::from_utf8(value).is_err())
    {
        out.extend(b"21 hdrcharset=BINARY\n");
    }
    for (key, value) in records {
        // The blank, the sign and the newline.
        let rest = key.len() + value.len() + 3;
        let mut length = rest;
        while rest + length.to_string().len() != length {
            length = rest + length.to_string().len();
        }
        out.extend(format!("{length} {key}=").bytes());
        out.extend(value);
        out.push(b'\n');
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_record_counts_its_own_length() {
        let value = |n: usize| vec![b'x'; n];
        for n in [1, 90, 91, 92, 93, 989, 990, 991] {
            let record = extended(&[("path", value(n))]);
            let said = record.split(|&b| b == b' ').next().unwrap();
            let said: usize = std::str::from_utf8(said).unwrap().parse().unwrap();
            assert_eq!(said, record.len());
        }
    }

    #[test]
    fn a_name_of_bytes_is_kept_and_marked() {
        let record = extended(&[("path", b"a\xff".to_vec())]);
        assert_eq!(record, b"21 hdrcharset=BINARY\n11 path=a\xff\n");
        assert_eq!(&field("한a\n".as_bytes(), 5), b"?a\n\0\0");
    }
}
