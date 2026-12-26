//! A zip archive of texts, packed by deflate (PKWARE's APPNOTE, 4.3): what a workbook is.

use std::io::Write as _;

use ct_sys::time;
use flate2::write::DeflateEncoder;
use flate2::{Compression, Crc};

/// The version of the format deflate needs (2.0), by a Unix system.
const VERSION: u16 = 20;
const MADE_BY: u16 = (3 << 8) | VERSION;
const DEFLATED: u16 = 8;
/// A file its owner alone may read and write, as Unix modes stand in the archive.
const MODE: u32 = 0o600 << 16;

/// An archive being put together; its members have the time it was begun.
#[derive(Debug, Default)]
pub(crate) struct Zip {
    out: Vec<u8>,
    directory: Vec<u8>,
    members: u16,
    /// The time and the date as DOS had them, seconds by twos.
    at: [u16; 2],
}

fn low(value: usize) -> u32 {
    // An archive past 4 GiB needs another format; a bill has a few kilobytes.
    u32::try_from(value).unwrap_or(u32::MAX)
}

fn short(value: i32) -> u16 {
    u16::try_from(value).unwrap_or(0)
}

/// The bytes packed.
fn packed(bytes: &[u8]) -> Vec<u8> {
    let mut encoder = DeflateEncoder::new(Vec::new(), Compression::default());
    // Into memory, which takes every write.
    drop(encoder.write_all(bytes));
    encoder.finish().unwrap_or_default()
}

impl Zip {
    pub(crate) fn new() -> Self {
        let now = time::local(time::seconds_now());
        let [year, month, day]: [i32; 3] =
            [now.year().into(), now.month().into(), now.day().into()];
        let [hour, minute, second] = [now.hour(), now.minute(), now.second()].map(i32::from);
        let date: i32 = ((year - 1980) << 9) | (month << 5) | day;
        Zip {
            at: [
                short((hour << 11) | (minute << 5) | second.div_euclid(2)),
                short(date),
            ],
            ..Zip::default()
        }
    }

    pub(crate) fn add(&mut self, name: &str, text: &str) {
        let data = packed(text.as_bytes());
        let mut sum = Crc::new();
        sum.update(text.as_bytes());
        let start = low(self.out.len());
        // What a member's own header and the directory say of it alike.
        let mut said = Vec::new();
        for value in [VERSION, 0, DEFLATED, self.at[0], self.at[1]] {
            said.extend(value.to_le_bytes());
        }
        for value in [sum.sum(), low(data.len()), low(text.len())] {
            said.extend(value.to_le_bytes());
        }
        said.extend(short(i32::try_from(name.len()).unwrap_or(0)).to_le_bytes());
        said.extend([0, 0]);
        self.out.extend(b"PK\x03\x04");
        self.out.extend(&said);
        self.out.extend(name.as_bytes());
        self.out.extend(data);
        self.directory.extend(b"PK\x01\x02");
        self.directory.extend(MADE_BY.to_le_bytes());
        self.directory.extend(said);
        self.directory.extend([0; 6]);
        self.directory.extend(MODE.to_le_bytes());
        self.directory.extend(start.to_le_bytes());
        self.directory.extend(name.as_bytes());
        self.members += 1;
    }

    pub(crate) fn finish(mut self) -> Vec<u8> {
        let (start, size) = (low(self.out.len()), low(self.directory.len()));
        self.out.append(&mut self.directory);
        self.out.extend(b"PK\x05\x06\0\0\0\0");
        for _ in 0..2 {
            self.out.extend(self.members.to_le_bytes());
        }
        self.out.extend(size.to_le_bytes());
        self.out.extend(start.to_le_bytes());
        self.out.extend([0, 0]);
        self.out
    }
}
