//! What a restore test reads of a set: whole gzip files, and whether an archive holds anything.

use std::fmt::Write as _;
use std::fs::{self, File};
use std::io::{self, BufReader, Read};
use std::path::Path;

use flate2::bufread::MultiGzDecoder;

use super::Error;

const BLOCK: usize = 512;
/// The same as a count of bytes read.
const BLOCK_BYTES: u64 = 512;
/// What a gzip file begins with.
const GZIP: [u8; 2] = [0x1f, 0x8b];

/// All a gzip file holds.
pub(crate) fn unpacked(path: &Path) -> Result<Vec<u8>, Error> {
    let packed = fs::read(path).map_err(|error| Error::file(path, error))?;
    if packed.is_empty() {
        return Ok(packed);
    }
    let magic = packed.get(..2).unwrap_or(&packed);
    if magic != GZIP {
        return Err(Error::Said(format!(
            "Not a gzipped file ({})",
            shown(magic)
        )));
    }
    let mut held = Vec::new();
    match MultiGzDecoder::new(packed.as_slice()).read_to_end(&mut held) {
        Ok(_) => Ok(held),
        Err(error) if error.kind() == io::ErrorKind::UnexpectedEof => Err(Error::Said(
            "Compressed file ended before the end-of-stream marker was reached".to_owned(),
        )),
        Err(error) => Err(Error::Said(error.to_string())),
    }
}

/// `repr()` of some bytes.
fn shown(bytes: &[u8]) -> String {
    let mut out = String::from("b'");
    for &byte in bytes {
        match byte {
            b'\\' => out.push_str("\\\\"),
            b'\n' => out.push_str("\\n"),
            b'\r' => out.push_str("\\r"),
            b'\t' => out.push_str("\\t"),
            b' '..=b'~' => out.push(char::from(byte)),
            _ => {
                let written = write!(out, "\\x{byte:02x}");
                debug_assert!(written.is_ok(), "writing to a String cannot fail");
            }
        }
    }
    out.push('\'');
    out
}

/// Why a file is no archive that can be read.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
enum Broken {
    #[error("file could not be opened successfully")]
    Unknown,
    #[error("unexpected end of data")]
    Short,
}

/// Whether a tar archive, compressed or not, has an entry in it. All of it is read, so one that
/// was cut short is found.
pub(crate) fn has_entries(path: &Path) -> Result<bool, Error> {
    let open = || {
        File::open(path)
            .map(BufReader::new)
            .map_err(|error| Error::file(path, error))
    };
    let found = match entries(MultiGzDecoder::new(open()?)) {
        Err(Broken::Unknown) => entries(open()?),
        found => found,
    };
    found
        .map(|count| count > 0)
        .map_err(|why| Error::Said(why.to_string()))
}

/// How many entries an archive has.
fn entries(mut archive: impl Read) -> Result<u64, Broken> {
    let (mut count, mut first) = (0, true);
    loop {
        let mut head = Vec::with_capacity(BLOCK);
        let whole = (&mut archive)
            .take(BLOCK_BYTES)
            .read_to_end(&mut head)
            .is_ok_and(|read| read == BLOCK);
        if whole && head.iter().all(|&byte| byte == 0) {
            return Ok(count);
        }
        let Some(header) = whole.then(|| read(&head)).flatten() else {
            // What is no header ends an archive, unless nothing came before it.
            return if first {
                Err(Broken::Unknown)
            } else {
                Ok(count)
            };
        };
        first = false;
        let padded = header.size.next_multiple_of(BLOCK_BYTES);
        let passed = io::copy(&mut (&mut archive).take(padded), &mut io::sink());
        if !passed.is_ok_and(|passed| passed == padded) {
            return Err(Broken::Short);
        }
        count += u64::from(!header.extends);
    }
}

struct Header {
    /// The bytes that follow it.
    size: u64,
    /// Whether those only say more of the entry after it.
    extends: bool,
}

/// The header in a block, None for a block that is none.
fn read(head: &[u8]) -> Option<Header> {
    let sum = octal(head.get(148..156)?)?;
    let (before, after) = (head.get(..148)?, head.get(156..)?);
    let own: u64 = before.iter().chain(after).map(|&b| u64::from(b)).sum();
    // The checksum's own place counts as eight blanks.
    if own + 8 * u64::from(b' ') != sum {
        return None;
    }
    let kind = head.get(156)?;
    Some(Header {
        size: octal(head.get(124..136)?)?,
        extends: matches!(kind, b'x' | b'g' | b'L' | b'K' | b'X'),
    })
}

fn octal(field: &[u8]) -> Option<u64> {
    let text = field.split(|&byte| byte == 0).next()?;
    let text = std::str::from_utf8(text).ok()?.trim();
    if text.is_empty() {
        return Some(0);
    }
    u64::from_str_radix(text, 8).ok()
}
