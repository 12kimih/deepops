//! What a restore test reads of a set: whole gzip files, and whether an archive holds anything.

use std::fmt::Write as _;
use std::fs::File;
use std::io::{self, BufRead as _, BufReader, Read};
use std::path::Path;

use flate2::bufread::MultiGzDecoder;

use super::Error;

const BLOCK: usize = 512;
/// The same as a count of bytes read.
const BLOCK_BYTES: u64 = 512;
/// What a gzip file begins with.
const GZIP: [u8; 2] = [0x1f, 0x8b];

/// What a gzip file holds, as it is read; None for a file of nothing.
fn opened(path: &Path) -> Result<Option<MultiGzDecoder<BufReader<File>>>, Error> {
    let failed = |error| Error::file(path, error);
    let mut packed = BufReader::new(File::open(path).map_err(failed)?);
    let start = packed.fill_buf().map_err(failed)?;
    if start.is_empty() {
        return Ok(None);
    }
    let magic = start.get(..2).unwrap_or(start);
    if magic != GZIP {
        return Err(Error::Said(format!(
            "Not a gzipped file ({})",
            shown(magic)
        )));
    }
    Ok(Some(MultiGzDecoder::new(packed)))
}

/// All a gzip file holds.
pub(crate) fn unpacked(path: &Path) -> Result<Vec<u8>, Error> {
    let mut held = Vec::new();
    if let Some(mut packed) = opened(path)? {
        let read = packed.read_to_end(&mut held);
        read.map_err(|error| Error::Said(Broken::of(&error).to_string()))?;
    }
    Ok(held)
}

/// Reads a gzip file to its end, where its own checksum is: tar stops at the last entry, and one
/// damaged inside would list its names and pass.
pub(crate) fn check_whole(path: &Path) -> Result<(), Error> {
    let Some(mut packed) = opened(path)? else {
        return Ok(());
    };
    match io::copy(&mut packed, &mut io::sink()) {
        Ok(_) => Ok(()),
        Err(error) => Err(Error::Said(Broken::of(&error).to_string())),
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
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
enum Broken {
    #[error("file could not be opened successfully")]
    Unknown,
    #[error("unexpected end of data")]
    Short,
    #[error("Compressed file ended before the end-of-stream marker was reached")]
    Cut,
    /// Damaged inside, in the words of what unpacks it.
    #[error("{0}")]
    Damaged(String),
}

impl Broken {
    fn of(error: &io::Error) -> Self {
        match error.kind() {
            io::ErrorKind::UnexpectedEof => Broken::Cut,
            _ => Broken::Damaged(error.to_string()),
        }
    }
}

/// Whether a tar archive, compressed or not, has an entry in it. All of it is read, so one that
/// was cut short is found.
pub(crate) fn has_entries(path: &Path) -> Result<bool, Error> {
    let open = || {
        File::open(path)
            .map(BufReader::new)
            .map_err(|error| Error::file(path, error))
    };
    let (mut plain, packed) = (open()?, open()?);
    let empty = plain
        .fill_buf()
        .map_err(|error| Error::file(path, error))?
        .is_empty();
    let found = match entries(MultiGzDecoder::new(packed)) {
        // A file of nothing is no gzip cut short.
        _ if empty => Err(Broken::Unknown),
        Err(Broken::Unknown) => entries(plain),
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
        let whole = match (&mut archive).take(BLOCK_BYTES).read_to_end(&mut head) {
            Ok(read) => read == BLOCK,
            // What is not compressed at all is read as it is.
            Err(error) if error.kind() == io::ErrorKind::InvalidInput => false,
            Err(error) => return Err(Broken::of(&error)),
        };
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
        if passed.map_err(|error| Broken::of(&error))? != padded {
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
