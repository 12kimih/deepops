//! What a terminal's compiled description says of its colours (term(5)), read as ncurses reads it.

use std::env;
use std::fs;
use std::path::PathBuf;

/// The number of a terminal's colours stands 14th among the numbers every description has.
const COLOURS: usize = 13;
const MAGIC_16: u16 = 0o432;
const MAGIC_32: u16 = 0o1036;

pub(crate) struct Description {
    /// None where the description does not say.
    pub(crate) colours: Option<i64>,
    /// It takes colours as red, green and blue (the extended RGB or Tc).
    pub(crate) direct: bool,
}

/// The description of a terminal; None where the host has none.
pub(crate) fn describe(term: &str) -> Option<Description> {
    let first = term.chars().next().filter(|_| !term.contains('/'))?;
    let read = |directory: PathBuf| {
        let by_letter = directory.join(first.to_string()).join(term);
        let by_code = directory.join(format!("{:x}", u32::from(first))).join(term);
        fs::read(by_letter).or_else(|_| fs::read(by_code)).ok()
    };
    let bytes = directories().into_iter().find_map(read)?;
    parse(&bytes)
}

/// Where ncurses looks: $TERMINFO, ~/.terminfo, $`TERMINFO_DIRS`, then the system's.
fn directories() -> Vec<PathBuf> {
    let mut found: Vec<PathBuf> = env::var_os("TERMINFO")
        .map(PathBuf::from)
        .into_iter()
        .collect();
    found.extend(env::var_os("HOME").map(|home| PathBuf::from(home).join(".terminfo")));
    if let Some(listed) = env::var_os("TERMINFO_DIRS") {
        found.extend(env::split_paths(&listed).filter(|path| !path.as_os_str().is_empty()));
    }
    found.extend(["/etc/terminfo", "/lib/terminfo", "/usr/share/terminfo"].map(PathBuf::from));
    found
}

/// The description's little-endian numbers, read one after another.
struct Numbers<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl Numbers<'_> {
    fn short(&mut self) -> Option<u16> {
        let pair = self.bytes.get(self.at..self.at + 2)?;
        self.at += 2;
        Some(u16::from_le_bytes(pair.try_into().ok()?))
    }

    fn size(&mut self) -> Option<usize> {
        // An absent table has the size -1.
        self.short()
            .map(|n| if n > 0x7fff { 0 } else { usize::from(n) })
    }
}

fn number_at(bytes: &[u8], at: usize, wide: bool) -> Option<i64> {
    if wide {
        return Some(i64::from(i32::from_le_bytes(
            bytes.get(at..at + 4)?.try_into().ok()?,
        )));
    }
    Some(i64::from(i16::from_le_bytes(
        bytes.get(at..at + 2)?.try_into().ok()?,
    )))
}

fn parse(bytes: &[u8]) -> Option<Description> {
    let mut header = Numbers { bytes, at: 0 };
    let wide = match header.short()? {
        MAGIC_16 => false,
        MAGIC_32 => true,
        _ => return None,
    };
    let number_size = if wide { 4 } else { 2 };
    let (names, flags, numbers) = (header.size()?, header.size()?, header.size()?);
    let (strings, table) = (header.size()?, header.size()?);
    let numbers_at = (header.at + names + flags).next_multiple_of(2);
    let colours = (numbers > COLOURS)
        .then(|| number_at(bytes, numbers_at + COLOURS * number_size, wide))
        .flatten();
    let end = numbers_at + numbers * number_size + strings * 2 + table;
    let direct = extended(bytes, end.next_multiple_of(2), number_size).unwrap_or(false);
    Some(Description {
        colours: colours.filter(|&n| n >= 0),
        direct,
    })
}

/// Whether the extended part, which has names of its own, sets the flag RGB or Tc.
fn extended(bytes: &[u8], at: usize, number_size: usize) -> Option<bool> {
    let mut header = Numbers { bytes, at };
    let (flags, numbers, strings) = (header.size()?, header.size()?, header.size()?);
    let (_, table) = (header.size()?, header.size()?);
    let flags_at = header.at;
    let offsets_at = (flags_at + flags).next_multiple_of(2) + numbers * number_size;
    let names_count = flags + numbers + strings;
    let table_at = offsets_at + (strings + names_count) * 2;
    let text = bytes.get(table_at..table_at + table)?;
    // The names come after the values of the strings, whose end the last value's offset tells.
    let mut values_end = 0;
    for i in 0..strings {
        let Ok(offset) = usize::try_from(number_at(bytes, offsets_at + i * 2, false)?) else {
            continue;
        };
        let length = text.get(offset..)?.iter().position(|&b| b == 0)?;
        values_end = values_end.max(offset + length + 1);
    }
    for i in 0..flags {
        let offset =
            usize::try_from(number_at(bytes, offsets_at + (strings + i) * 2, false)?).ok()?;
        let name = text.get(values_end + offset..)?.split(|&b| b == 0).next()?;
        if (name == b"RGB" || name == b"Tc") && bytes.get(flags_at + i) == Some(&1) {
            return Some(true);
        }
    }
    Some(false)
}
