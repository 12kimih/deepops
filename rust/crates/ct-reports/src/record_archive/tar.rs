//! An archive of files as POSIX.1-2001 has it (pax): each file's header, after an extended one for
//! what a plain header cannot hold (a long name, one past ASCII, the time's fraction).

use std::collections::HashMap;
use std::fs::{File, Metadata};
use std::io::{self, Read as _, Write};
use std::os::unix::ffi::OsStrExt as _;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};

use ct_sys::accounts;
use ct_sys::digest::{Algorithm, Digest};
use ct_sys::exits::Failure;
use ct_text::number::{float, float_repr, round};
use nix::unistd::{Gid, Group};

const BLOCK: usize = 512;
/// What an archive's length is a multiple of.
const RECORD: u64 = 20 * 512;
/// The kinds of a member: a file, another name of one before it, an extended header.
const FILE: u8 = b'0';
const LINK: u8 = b'1';
const EXTENDED: u8 = b'x';

/// When a file was last written, as Python has a time: seconds with their fraction.
pub(super) fn written(file: &Metadata) -> f64 {
    float(file.mtime()) + float(file.mtime_nsec()) * 1e-9
}

/// One header's fields.
#[derive(Default)]
struct Header<'a> {
    name: &'a [u8],
    link: &'a [u8],
    kind: u8,
    mode: u32,
    ids: [u32; 2],
    size: u64,
    time: i64,
    owner: &'a str,
    group: &'a str,
}

/// A text in a field: past ASCII a "?" a character, cut to its length.
fn text(field: &mut [u8], value: &[u8]) {
    let shown = String::from_utf8_lossy(value);
    let bytes = shown
        .chars()
        .map(|c| if c.is_ascii() { c as u8 } else { b'?' });
    for (place, byte) in field.iter_mut().zip(bytes) {
        *place = byte;
    }
}

/// A number in octal, its field ended by a NUL.
fn octal(field: &mut [u8], value: u64) {
    let digits = format!("{value:0width$o}", width = field.len().saturating_sub(1));
    for (place, byte) in field.iter_mut().zip(digits.bytes()) {
        *place = byte;
    }
}

impl Header<'_> {
    fn block(&self) -> [u8; BLOCK] {
        let mut out = [0; BLOCK];
        let mut left = out.as_mut_slice();
        let mut field = |length: usize| {
            let (field, rest) = std::mem::take(&mut left)
                .split_at_mut_checked(length)
                .unwrap_or_default();
            left = rest;
            field
        };
        text(field(100), self.name);
        octal(field(8), u64::from(self.mode & 0o7777));
        for id in self.ids {
            octal(field(8), id.into());
        }
        octal(field(12), self.size);
        octal(field(12), u64::try_from(self.time).unwrap_or(0));
        let sum = field(8);
        sum.fill(b' ');
        field(1).fill(self.kind);
        text(field(100), self.link);
        text(field(8), b"ustar\x0000");
        text(field(32), self.owner.as_bytes());
        text(field(32), self.group.as_bytes());
        let total: u64 = out.iter().map(|byte| u64::from(*byte)).sum();
        // Six digits and a NUL; the last of the eight stays a space.
        if let Some(sum) = out.get_mut(148..155) {
            octal(sum, total);
            if let Some(end) = sum.last_mut() {
                *end = 0;
            }
        }
        out
    }
}

/// What an extended header adds: names and their values.
#[derive(Default)]
struct More(Vec<(&'static str, Vec<u8>)>);

impl More {
    /// A name that a plain header cannot hold: past ASCII, or longer than its field.
    fn name(&mut self, key: &'static str, value: &[u8], longest: usize) {
        if !value.is_ascii() || value.len() > longest {
            self.0.push((key, value.to_vec()));
        }
    }

    fn records(&self) -> Vec<u8> {
        let mut out = Vec::new();
        // Bytes that are no UTF-8 are said to stand as they are.
        if self
            .0
            .iter()
            .any(|(_, value)| std::str::from_utf8(value).is_err())
        {
            out.extend(b"21 hdrcharset=BINARY\n");
        }
        for (key, value) in &self.0 {
            // A record begins with its own length, that number's digits among it.
            let bare = key.len() + value.len() + 3;
            let mut length = 0;
            loop {
                let next = bare + length.to_string().len();
                if next == length {
                    break;
                }
                length = next;
            }
            out.extend(format!("{length} {key}=").bytes());
            out.extend(value);
            out.push(b'\n');
        }
        out
    }
}

/// An archive being written.
pub(super) struct Tar<'w, W> {
    out: &'w mut W,
    size: u64,
    /// The name each file was archived under first, by its device and inode, with its digest.
    seen: HashMap<(u64, u64), (PathBuf, String)>,
}

impl<'w, W: Write> Tar<'w, W> {
    pub(super) fn new(out: &'w mut W) -> Self {
        Tar {
            out,
            size: 0,
            seen: HashMap::new(),
        }
    }

    fn put(&mut self, bytes: &[u8]) -> io::Result<()> {
        self.size += u64::try_from(bytes.len()).unwrap_or(0);
        self.out.write_all(bytes)
    }

    /// Fills the last block of a content of this size.
    fn fill(&mut self, size: u64) -> io::Result<()> {
        let block = u64::try_from(BLOCK).unwrap_or(1);
        let short = usize::try_from(size.next_multiple_of(block) - size).unwrap_or(0);
        self.put([0; BLOCK].get(..short).unwrap_or_default())
    }

    fn header(&mut self, mut header: Header<'_>, more: &More) -> io::Result<()> {
        if !more.0.is_empty() {
            let records = more.records();
            let size = u64::try_from(records.len()).unwrap_or(0);
            let extended = Header {
                name: b"././@PaxHeader",
                kind: EXTENDED,
                size,
                ..Header::default()
            };
            self.put(&extended.block())?;
            self.put(&records)?;
            self.fill(size)?;
        }
        for (key, _) in &more.0 {
            if *key == "size" {
                header.size = 0;
            }
        }
        self.put(&header.block())
    }

    /// Adds a file under a name; its digest. `target` names the archive where it cannot be written.
    pub(super) fn add(
        &mut self,
        path: &Path,
        name: &Path,
        target: &Path,
    ) -> Result<String, Failure> {
        let failed = |error| Failure::file(path, error);
        let theirs = |error| Failure::file(target, error);
        let look = path.symlink_metadata().map_err(failed)?;
        let which = (look.dev(), look.ino());
        let first = self.seen.get(&which).filter(|_| look.nlink() > 1).cloned();
        let owner = accounts::by_uid(look.uid())
            .map(|user| user.name)
            .unwrap_or_default();
        let group = Group::from_gid(Gid::from_raw(look.gid())).ok().flatten();
        let group = group.map(|group| group.name).unwrap_or_default();
        let link = first
            .as_ref()
            .map(|(name, _)| name.clone())
            .unwrap_or_default();
        let size = if first.is_some() { 0 } else { look.size() };
        let mut more = More::default();
        more.name("path", name.as_os_str().as_bytes(), 100);
        more.name("linkpath", link.as_os_str().as_bytes(), 100);
        more.name("uname", owner.as_bytes(), 32);
        more.name("gname", group.as_bytes(), 32);
        if size >= 1 << 33 {
            more.0.push(("size", size.to_string().into_bytes()));
        }
        let time = written(&look);
        more.0.push(("mtime", float_repr(time).into_bytes()));
        let header = Header {
            name: name.as_os_str().as_bytes(),
            link: link.as_os_str().as_bytes(),
            kind: if first.is_some() { LINK } else { FILE },
            mode: look.mode(),
            ids: [look.uid(), look.gid()],
            size,
            time: round(time),
            owner: &owner,
            group: &group,
        };
        self.header(header, &more).map_err(theirs)?;
        if let Some((_, digest)) = first {
            return Ok(digest);
        }
        let mut file = File::open(path).map_err(failed)?.take(size);
        let (mut digest, mut buffer) = (Digest::new(Algorithm::Sha256), vec![0; 1 << 16]);
        let mut left = size;
        while left > 0 {
            let count = file.read(&mut buffer).map_err(failed)?;
            let bytes = buffer.get(..count).unwrap_or_default();
            if bytes.is_empty() {
                // It grew shorter since the look.
                let short = io::Error::other("unexpected end of data");
                return Err(Failure::File {
                    path: None,
                    error: short,
                });
            }
            digest.update(bytes);
            self.put(bytes).map_err(theirs)?;
            left -= u64::try_from(count).unwrap_or(left);
        }
        self.fill(size).map_err(theirs)?;
        let digest = digest.hex();
        self.seen.insert(which, (name.to_owned(), digest.clone()));
        Ok(digest)
    }

    /// Ends the archive: two empty blocks, and as many more as make its length whole.
    pub(super) fn finish(mut self) -> io::Result<()> {
        self.put(&[0; 2 * BLOCK])?;
        let short = self.size.next_multiple_of(RECORD) - self.size;
        for _ in 0..short.div_euclid(u64::try_from(BLOCK).unwrap_or(1)) {
            self.put(&[0; BLOCK])?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_record_counts_the_digits_of_its_own_length() {
        let mut more = More::default();
        more.0.push(("path", vec![b'a'; 91]));
        let records = more.records();
        assert_eq!(records.len(), 101);
        assert!(records.starts_with(b"101 path=a"));
    }
}
