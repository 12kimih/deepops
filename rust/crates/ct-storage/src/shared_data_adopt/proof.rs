//! What a file is found to be: git's name for it, its S3 `ETag`, or its sha256.

use std::fs::{self, File};
use std::io::{self, Read as _};
use std::os::unix::fs::MetadataExt as _;
use std::path::Path;
use std::time::{Duration, Instant};

use ct_sys::digest::{Algorithm, Digest};
use ct_sys::exits::{Failure, reason};
use ct_sys::files::write_atomic;
use ct_sys::signals;
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object, parse};
use ct_text::number::float;
use md5::{Digest as _, Md5};
use nix::fcntl::{PosixFadviseAdvice, posix_fadvise};

use super::manifest::{Manifest, Proof, Published};
use super::zip;
use crate::amount::Amount;
use crate::names;

const CHUNK: usize = 4 << 20;
/// Bytes a second a check reads: a fraction of what the shared disks give, as people work on
/// them.
pub(crate) const VERIFY_RATE: f64 = (192 << 20) as f64;
const MIB: i64 = 1 << 20;
/// S3 takes parts of 5 MiB to 5 GiB, and the tools that upload them a whole number of MiB.
const LEAST_PART: i64 = 5;
const LARGEST_PART: i64 = 5 << 10;
/// An `ETag` names its parts' count, not their size: the sizes tried are those of whole
/// mebibytes that give that count, as many at most.
const SIZES_TRIED: usize = 64;
/// How many files and bytes are read between two saves of what was found: some seconds' worth,
/// all that a check cut short reads again. The record names every file, so one save a file
/// would write it whole as often as there are files.
const SAVED_EVERY: Amount = Amount {
    files: 1000,
    bytes: 1 << 30,
};

/// Holds reads to a rate: each waits until its bytes would have come at it.
pub(crate) struct Pace {
    rate: f64,
    began: Instant,
    /// When what was read so far is due, in seconds since the beginning.
    due: f64,
    /// The bytes read so far.
    taken: i64,
}

impl Pace {
    pub(crate) fn new(rate: f64) -> Self {
        Pace {
            rate,
            began: Instant::now(),
            due: 0.0,
            taken: 0,
        }
    }

    /// Waits after so many bytes; a second of quiet at most is made up for.
    pub(super) fn read(&mut self, bytes: usize) -> io::Result<()> {
        let now = self.began.elapsed().as_secs_f64();
        let bytes = i64::try_from(bytes).unwrap_or(i64::MAX);
        self.taken = self.taken.saturating_add(bytes);
        self.due = self.due.max(now - 1.0) + float(bytes) / self.rate;
        let ahead = self.due - now;
        if ahead > 0.0 {
            signals::sleep(Duration::from_secs_f64(ahead))
                .map_err(|_stopped| io::Error::from(io::ErrorKind::Interrupted))?;
        }
        Ok(())
    }
}

/// Reads a file once from start to end, each chunk to every sink; its size.
fn read_whole(file: &File, pace: &mut Pace, mut sink: impl FnMut(&[u8])) -> io::Result<i64> {
    let mut buffer = vec![0; CHUNK];
    let mut file = file;
    let mut size = 0;
    loop {
        let read = match file.read(&mut buffer) {
            Ok(0) => break,
            Ok(read) => read,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {
                signals::check().map_err(|_stopped| error)?;
                continue;
            }
            Err(error) => return Err(error),
        };
        sink(buffer.get(..read).unwrap_or_default());
        size += i64::try_from(read).unwrap_or(i64::MAX);
        pace.read(read)?;
    }
    // Nobody else asked for these pages; a filesystem that does not take the advice keeps them.
    _ = posix_fadvise(file, 0, 0, PosixFadviseAdvice::POSIX_FADV_DONTNEED);
    Ok(size)
}

fn hex_md5(digest: Md5) -> String {
    let half = |half: u8| char::from_digit(half.into(), 16);
    let digits = |byte: u8| [half(byte >> 4), half(byte & 15)].into_iter().flatten();
    digest.finalize().into_iter().flat_map(digits).collect()
}

/// The sha256 a hub's pointer and a file without a proof go by.
fn sha256(file: &File, pace: &mut Pace) -> io::Result<String> {
    let mut digest = Digest::new(Algorithm::Sha256);
    read_whole(file, pace, |data| digest.update(data))?;
    Ok(digest.hex())
}

/// Git's name for the file as it is now: its content's, or its LFS pointer's.
fn oid(file: &File, lfs: bool, pace: &mut Pace) -> io::Result<String> {
    let size = file.metadata()?.size();
    let mut named = Digest::new(Algorithm::Sha1);
    if lfs {
        let content = sha256(file, pace)?;
        let pointer = format!(
            "version https://git-lfs.github.com/spec/v1\noid sha256:{content}\nsize {size}\n"
        );
        named.update(format!("blob {}\0", pointer.len()).as_bytes());
        named.update(pointer.as_bytes());
    } else {
        named.update(format!("blob {size}\0").as_bytes());
        read_whole(file, pace, |data| named.update(data))?;
    }
    Ok(named.hex())
}

/// The MD5s of a stream's parts of one size, as S3 makes a multipart upload's `ETag`.
struct Parts {
    size: usize,
    left: usize,
    part: Md5,
    digests: Vec<u8>,
}

impl Parts {
    fn new(size: usize) -> Self {
        Parts {
            size,
            left: size,
            part: Md5::new(),
            digests: Vec::new(),
        }
    }

    fn update(&mut self, mut data: &[u8]) {
        while !data.is_empty() {
            let (here, rest) = data.split_at(self.left.min(data.len()));
            self.part.update(here);
            self.left -= here.len();
            data = rest;
            if self.left == 0 {
                self.close();
            }
        }
    }

    fn close(&mut self) {
        if self.left < self.size {
            self.digests.extend(self.part.finalize_reset());
        }
        self.left = self.size;
    }

    fn etag(mut self) -> String {
        self.close();
        let count = self.digests.chunks(16).count();
        format!("{}-{count}", hex_md5(Md5::new_with_prefix(&self.digests)))
    }
}

/// The whole-MiB part sizes, the least first, that cut so many bytes into so many parts.
pub fn part_sizes(size: i64, count: i64) -> Vec<i64> {
    let up = |n: i64, by: i64| n.div_euclid(by) + i64::from(n.rem_euclid(by) != 0);
    let mut found = Vec::new();
    let mut mebibytes = up(up(size, count), MIB).max(LEAST_PART);
    // The largest part first: past it the product may be past what a figure holds.
    while mebibytes <= LARGEST_PART
        && mebibytes * MIB * (count - 1) < size
        && found.len() < SIZES_TRIED
    {
        if up(size, mebibytes * MIB) == count {
            found.push(mebibytes * MIB);
        }
        mebibytes += 1;
    }
    found
}

/// The S3 `ETag` of the file as it is now, in the form of the published one. Each part size
/// that gives the published count is tried in the one read.
fn etag(file: &File, published: &str, pace: &mut Pace) -> io::Result<String> {
    let count = published
        .split_once('-')
        .and_then(|(_, count)| count.parse().ok());
    let Some(count) = count else {
        let mut whole = Md5::new();
        read_whole(file, pace, |data| whole.update(data))?;
        return Ok(hex_md5(whole));
    };
    let size = i64::try_from(file.metadata()?.size()).unwrap_or(i64::MAX);
    let sizes = part_sizes(size, count).into_iter();
    let mut tried: Vec<Parts> = sizes
        .filter_map(|n| usize::try_from(n).ok())
        .map(Parts::new)
        .collect();
    if tried.is_empty() {
        return Ok(format!(
            "no part size of whole MiBs cuts it into {count} parts"
        ));
    }
    read_whole(file, pace, |data| {
        for parts in &mut tried {
            parts.update(data);
        }
    })?;
    let mut etags = tried.into_iter().map(Parts::etag).peekable();
    let first = etags.peek().cloned().unwrap_or_default();
    Ok(etags.find(|etag| etag == published).unwrap_or(first))
}

/// What a file is found to be against its proof; without one, its sha256 or why it fails its
/// own checks (a zip archive's).
fn check(path: &Path, published: &Published, pace: &mut Pace) -> io::Result<String> {
    let file = File::open(path)?;
    match &published.proof {
        Proof::Git { lfs, .. } => oid(&file, *lfs, pace),
        Proof::S3 { etag: own } => etag(&file, own, pace),
        Proof::None => {
            let digest = sha256(&file, pace)?;
            let fault = if zip::is_archive(&file, pace) {
                zip::fault(&file, pace)
            } else {
                None
            };
            Ok(fault.unwrap_or_else(|| format!("sha256:{digest}")))
        }
    }
}

fn is_good(found: Option<&str>, published: &Published) -> bool {
    match published.expected() {
        Some(expected) => found == Some(expected),
        None => found.is_some_and(|found| found.starts_with("sha256:")),
    }
}

/// What the check of an entry came to.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Verified {
    pub(crate) files: i64,
    /// Each file that differs, with what it was found to be.
    pub(crate) bad: Vec<String>,
    /// How many files had no proof but their own.
    unproved: i64,
}

impl Verified {
    pub(crate) fn to_json(&self) -> Json {
        object([
            ("files", self.files.into()),
            ("bad", self.bad.clone().into()),
            ("unproved", self.unproved.into()),
        ])
    }
}

/// Checks every file of the manifest below a directory against its proof. `progress` keeps
/// what was found of each, so that a run cut short goes on where it was.
pub(crate) fn verify(
    place: &Path,
    manifest: &Manifest,
    progress: &Path,
    pace: &mut Pace,
) -> Result<Verified, Failure> {
    // One that is not there, or no record, starts the check anew.
    let text = fs::read_to_string(progress).unwrap_or_default();
    let mut found = match parse(&names::from_json(&text)) {
        Ok(Json::Map(found)) => found,
        _ => Map::new(),
    };
    let save = |found: &Map| {
        let text = dumps(&Json::Map(found.clone()), Style::default());
        write_atomic(progress, &(names::to_json(&text) + "\n"), 0o644)
    };
    let mut unsaved = Amount::default();
    for (path, published) in &manifest.files {
        if is_good(found.get(path).and_then(Json::as_str), published) {
            continue;
        }
        let before = pace.taken;
        let said = check(&place.join(names::path(path)), published, pace);
        if let Err(stopped) = signals::check() {
            // The file at hand was not read to its end.
            if unsaved.files > 0 {
                save(&found)?;
            }
            return Err(stopped);
        }
        let said = said.unwrap_or_else(|error| reason(&error));
        found.insert(path.as_str(), said.into());
        unsaved.add(1, pace.taken.saturating_sub(before));
        if unsaved.files >= SAVED_EVERY.files || unsaved.bytes >= SAVED_EVERY.bytes {
            save(&found)?;
            unsaved = Amount::default();
        }
    }
    if unsaved.files > 0 {
        save(&found)?;
    }
    let count = |n: usize| i64::try_from(n).unwrap_or(i64::MAX);
    let bad = manifest.files.iter().filter_map(|(path, published)| {
        let found = found.get(path).map_or("", Json::text);
        (!is_good(Some(found), published)).then(|| format!("{path}: {found}"))
    });
    let without = |published: &&Published| published.proof == Proof::None;
    Ok(Verified {
        files: count(manifest.files.len()),
        bad: bad.collect(),
        unproved: count(manifest.files.values().filter(without).count()),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parts_are_closed_by_size_and_at_the_end() {
        let mut parts = Parts::new(4);
        parts.update(b"abcdefghi");
        assert_eq!(parts.digests.len(), 32);
        assert!(parts.etag().ends_with("-3"));
        let mut whole = Parts::new(4);
        whole.update(b"abcd");
        assert!(whole.etag().ends_with("-1"));
    }
}
