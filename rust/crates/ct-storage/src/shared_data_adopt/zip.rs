//! Why a zip archive fails its own checks: its directory, and the CRC-32 of each member.
//!
//! Every member is read, not up to the first bad one: whoever decides on the archive needs how
//! much of it is damaged. The words are those of Python's zipfile, which the record has had
//! from the start.

use std::fs::File;
use std::io::{self, Read as _, Seek as _, SeekFrom};

use ct_sys::exits::numbered;
use ct_text::number::float;
use ct_text::text::{self, repr};
use flate2::{Crc, Decompress, FlushDecompress, Status};

use super::proof::Pace;

const END: &[u8] = b"PK\x05\x06";
const END_LENGTH: usize = 22;
const END_64: &[u8] = b"PK\x06\x06";
const END_64_LENGTH: usize = 56;
const LOCATOR_64: &[u8] = b"PK\x06\x07";
const LOCATOR_64_LENGTH: usize = 20;
const CENTRAL: &[u8] = b"PK\x01\x02";
const CENTRAL_LENGTH: usize = 46;
const LOCAL: &[u8] = b"PK\x03\x04";
const LOCAL_LENGTH: usize = 30;
/// The longest comment after the end record, which is looked for that far back.
const COMMENT: u64 = 1 << 16;
/// The newest version of the format that is read, times ten.
const NEWEST: u8 = 63;
/// A size or a place of 32 bits that stands for one of 64 in the extra field.
const IN_EXTRA: u64 = 0xffff_ffff;
const STORED: u16 = 0;
const DEFLATED: u16 = 8;
/// The names of the ways to pack that `repr` has.
const METHODS: [(u16, &str); 16] = [
    (1, "shrink"),
    (2, "reduce"),
    (3, "reduce"),
    (4, "reduce"),
    (5, "reduce"),
    (6, "implode"),
    (7, "tokenize"),
    (8, "deflate"),
    (9, "deflate64"),
    (10, "implode"),
    (12, "bzip2"),
    (14, "lzma"),
    (18, "terse"),
    (19, "lz77"),
    (97, "wavpack"),
    (98, "ppmd"),
];
/// How many damaged members a fault names.
const NAMED: usize = 5;
const CHUNK: usize = 1 << 20;
/// The upper half of code page 437, the names' encoding before UTF-8.
const CP437: &str = "ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■\u{a0}";

/// Why an archive cannot be read further.
enum Fault {
    /// The whole archive.
    Archive(String),
    /// The member at hand: it is damaged.
    Member,
}

impl From<io::Error> for Fault {
    fn from(error: io::Error) -> Self {
        Fault::Archive(numbered(&error))
    }
}

fn broken<T>(why: &str) -> Result<T, Fault> {
    Err(Fault::Archive(why.to_owned()))
}

/// The little-endian numbers of a record.
struct Record<'a>(&'a [u8]);

impl Record<'_> {
    fn number(&self, at: usize, length: usize) -> u64 {
        let bytes = self.0.get(at..at + length).unwrap_or_default();
        bytes
            .iter()
            .rev()
            .fold(0, |n, &byte| (n << 8) | u64::from(byte))
    }

    fn short(&self, at: usize) -> u16 {
        u16::try_from(self.number(at, 2)).unwrap_or_default()
    }

    fn long(&self, at: usize) -> u64 {
        self.number(at, 4)
    }
}

/// Where the central directory is.
struct End {
    size: u64,
    offset: u64,
    /// Where the record stands that says so.
    place: u64,
}

/// A member of the archive, by the central directory.
struct Member {
    name: String,
    /// The name as the directory has it, up to its end whatever is in it.
    whole_name: String,
    flags: u16,
    method: u16,
    crc: u32,
    packed: u64,
    size: u64,
    attributes: u32,
    header: i64,
    /// Where the next member, or the directory, begins.
    end: i64,
}

struct Archive<'a> {
    file: &'a File,
    pace: &'a mut Pace,
}

fn signed(n: u64) -> i64 {
    i64::try_from(n).unwrap_or(i64::MAX)
}

impl Archive<'_> {
    /// The bytes at a place, fewer where the file ends.
    fn read(&mut self, at: i64, length: u64) -> io::Result<Vec<u8>> {
        // A place before the file is the system's own refusal.
        let at = u64::try_from(at).map_err(|_negative| nix::errno::Errno::EINVAL)?;
        let mut file = self.file;
        file.seek(SeekFrom::Start(at))?;
        let mut data = Vec::new();
        file.take(length).read_to_end(&mut data)?;
        self.pace.read(data.len())?;
        Ok(data)
    }

    /// The end record; None where there is none, so no zip archive.
    fn end(&mut self) -> Result<Option<End>, Fault> {
        let size = self.file.metadata()?.len();
        let least = u64::try_from(END_LENGTH).unwrap_or_default();
        let Some(last) = size.checked_sub(least) else {
            return Ok(None);
        };
        let tail = self.read(signed(last), least)?;
        if tail.starts_with(END) && tail.ends_with(&[0, 0]) {
            return self.end_64(last, &tail).map(Some);
        }
        // An archive with a comment: the record is in the last bytes.
        let from = last.saturating_sub(COMMENT);
        let tail = self.read(signed(from), size - from)?;
        let Some(start) = tail.windows(END.len()).rposition(|window| window == END) else {
            return Ok(None);
        };
        let Some(record) = tail.get(start..start + END_LENGTH) else {
            return Ok(None);
        };
        let place = from + u64::try_from(start).unwrap_or_default();
        self.end_64(place, record).map(Some)
    }

    /// The end record at a place, with the figures of its 64-bit form where there is one.
    fn end_64(&mut self, place: u64, record: &[u8]) -> Result<End, Fault> {
        let record = Record(record);
        let plain = End {
            size: record.long(12),
            offset: record.long(16),
            place,
        };
        let wide = |length: usize| signed(u64::try_from(length).unwrap_or_default());
        let locator_at = signed(place) - wide(LOCATOR_64_LENGTH);
        if locator_at < 0 {
            return Ok(plain);
        }
        let data = self.read(locator_at, 20)?;
        let locator = Record(&data);
        if !data.starts_with(LOCATOR_64) {
            return Ok(plain);
        }
        if locator.long(4) != 0 || locator.long(16) > 1 {
            return broken("zipfiles that span multiple disks are not supported");
        }
        let told = signed(locator.number(8, 8));
        let expected = locator_at - wide(END_64_LENGTH);
        if told > expected {
            return broken("Corrupt zip64 end of central directory locator");
        }
        let mut data = self.read(told, 56)?;
        let mut extra = expected - told;
        if !data.starts_with(END_64) && told != expected {
            // Something stands before the archive: the record is where it should be by its size.
            data = self.read(expected, 56)?;
            extra = 0;
        }
        if !data.starts_with(END_64) {
            return broken("Zip64 end of central directory record not found");
        }
        let record = Record(&data);
        let (length, size, offset) = (
            signed(record.number(4, 8)),
            record.number(40, 8),
            record.number(48, 8),
        );
        if offset.checked_add(size).map(signed) != Some(told)
            || length.checked_add(12) != Some(wide(END_64_LENGTH) + extra)
        {
            return broken("Corrupt zip64 end of central directory record");
        }
        Ok(End {
            size,
            offset,
            place: u64::try_from(expected - extra).unwrap_or_default(),
        })
    }

    fn members(&mut self) -> Result<Vec<Member>, Fault> {
        let Some(end) = self.end()? else {
            return broken("File is not a zip file");
        };
        // More than 0 where the archive stands behind something else in its file.
        let before = signed(end.place) - signed(end.size) - signed(end.offset);
        let start = signed(end.offset) + before;
        let data = self.read(start, end.size)?;
        let mut rest = data.as_slice();
        let mut members = Vec::new();
        let mut taken = 0;
        while taken < end.size {
            let Some((head, tail)) = rest.split_at_checked(CENTRAL_LENGTH) else {
                return broken("Truncated central directory");
            };
            if !head.starts_with(CENTRAL) {
                return broken("Bad magic number for central directory");
            }
            let lengths = [28, 30, 32].map(|at| usize::from(Record(head).short(at)));
            let mut left = tail;
            let [name, extra, _comment] = lengths.map(|length| {
                let (part, after) = left.split_at(length.min(left.len()));
                left = after;
                part
            });
            rest = left;
            members.push(member(head, name, extra, before)?);
            taken +=
                u64::try_from(CENTRAL_LENGTH + lengths.iter().sum::<usize>()).unwrap_or(u64::MAX);
        }
        // Each ends where the one behind it begins, the last at the directory.
        let mut order: Vec<usize> = (0..members.len()).collect();
        order.sort_by_key(|&at| {
            std::cmp::Reverse(members.get(at).map_or(0, |member| member.header))
        });
        let mut end = start;
        for at in order {
            if let Some(member) = members.get_mut(at) {
                member.end = end;
                end = member.header;
            }
        }
        Ok(members)
    }

    /// Reads one member to its end and compares its CRC-32.
    fn check(&mut self, member: &Member) -> Result<(), Fault> {
        let length = |n: usize| u64::try_from(n).unwrap_or_default();
        let head = self.read(member.header, length(LOCAL_LENGTH))?;
        if head.len() != LOCAL_LENGTH || !head.starts_with(LOCAL) {
            return Err(Fault::Member);
        }
        let head = Record(&head);
        let mut at = member.header + 30;
        let name = self.read(at, u64::from(head.short(26)))?;
        at += signed(length(name.len()));
        at += signed(length(self.read(at, u64::from(head.short(28)))?.len()));
        if member.flags & 0x20 != 0 {
            return broken("compressed patched data (flag bit 5)");
        }
        if member.flags & 0x40 != 0 {
            return broken("strong encryption (flag bit 6)");
        }
        if decoded(&name, head.short(6)).ok().as_ref() != Some(&member.whole_name)
            || at.saturating_add(signed(member.packed)) > member.end
        {
            return Err(Fault::Member);
        }
        if member.flags & 1 != 0 {
            return broken(&format!(
                "File {} is encrypted, password required for extraction",
                member.shown()
            ));
        }
        match member.method {
            STORED => self.check_stored(member, at),
            DEFLATED => self.check_deflated(member, at),
            // Python has the decoders of two more; none is needed for what people bring here.
            12 => broken("compression type 12 (bzip2)"),
            14 => broken("compression type 14 (lzma)"),
            _ => broken("That compression method is not supported"),
        }
    }

    fn check_stored(&mut self, member: &Member, mut at: i64) -> Result<(), Fault> {
        let mut crc = Crc::new();
        let mut left = member.size.min(member.packed);
        while left > 0 {
            let data = self.read(at, left.min(1 << 20))?;
            if data.is_empty() {
                return Err(Fault::Member);
            }
            crc.update(&data);
            let read = u64::try_from(data.len()).unwrap_or_default();
            left -= read;
            at += signed(read);
        }
        if crc.sum() == member.crc {
            Ok(())
        } else {
            Err(Fault::Member)
        }
    }

    fn check_deflated(&mut self, member: &Member, mut at: i64) -> Result<(), Fault> {
        let mut crc = Crc::new();
        let mut inflate = Decompress::new(false);
        let (mut packed, mut left) = (member.packed, member.size);
        let mut out = vec![0; CHUNK];
        let mut data: Vec<u8> = Vec::new();
        let mut used = 0;
        while left > 0 {
            if used == data.len() && packed > 0 {
                data = self.read(at, packed.min(1 << 20))?;
                if data.is_empty() {
                    return Err(Fault::Member);
                }
                let read = u64::try_from(data.len()).unwrap_or_default();
                (packed, at, used) = (packed - read, at + signed(read), 0);
            }
            let (read, made) = (inflate.total_in(), inflate.total_out());
            let input = data.get(used..).unwrap_or_default();
            let status = inflate
                .decompress(input, &mut out, FlushDecompress::None)
                .map_err(|_broken| Fault::Member)?;
            used += usize::try_from(inflate.total_in() - read).unwrap_or_default();
            let made = inflate.total_out() - made;
            // What comes past the size the directory names is not of the member.
            let own = usize::try_from(made.min(left)).unwrap_or_default();
            crc.update(out.get(..own).unwrap_or_default());
            left -= made.min(left);
            if status == Status::StreamEnd || (made == 0 && packed == 0 && used == data.len()) {
                break;
            }
        }
        if crc.sum() == member.crc {
            Ok(())
        } else {
            Err(Fault::Member)
        }
    }
}

/// A name by its flags: UTF-8 or code page 437.
fn decoded(name: &[u8], flags: u16) -> Result<String, Fault> {
    if flags & 0x800 != 0 {
        return match String::from_utf8(name.to_vec()) {
            Ok(name) => Ok(name),
            // The words are those of a file's text, which is no text for the same reason.
            Err(error) => match text::of_file(error.into_bytes()) {
                Ok(name) => Ok(name),
                Err(error) => broken(&error.to_string()),
            },
        };
    }
    let mut upper = CP437.chars().collect::<Vec<char>>();
    upper.resize(128, '?');
    let character = |&byte: &u8| match byte.checked_sub(128) {
        Some(at) => upper.get(usize::from(at)).copied().unwrap_or('?'),
        None => char::from(byte),
    };
    Ok(name.iter().map(character).collect())
}

/// A member by its record in the central directory.
fn member(head: &[u8], name: &[u8], extra: &[u8], before: i64) -> Result<Member, Fault> {
    let record = Record(head);
    let whole_name = decoded(name, record.short(8))?;
    let version = head.get(6).copied().unwrap_or_default();
    if version > NEWEST {
        let version = float(i64::from(version)) / 10.0;
        return broken(&format!("zip file version {version:.1}"));
    }
    let (mut packed, mut size, mut header) = (record.long(20), record.long(24), record.long(42));
    let mut extra = extra;
    while let Some((kind, rest)) = extra.split_at_checked(4) {
        let (kind, length) = (Record(kind).short(0), Record(kind).short(2));
        let Some((mut data, after)) = rest.split_at_checked(length.into()) else {
            return broken(&format!("Corrupt extra field {kind:04x} (size={length})"));
        };
        if kind == 1 {
            let fields = [
                ("File size", &mut size),
                ("Compress size", &mut packed),
                ("Header offset", &mut header),
            ];
            for (field, value) in fields {
                if *value != IN_EXTRA {
                    continue;
                }
                let Some((wide, others)) = data.split_at_checked(8) else {
                    return broken(&format!("Corrupt zip64 extra field. {field} not found."));
                };
                *value = Record(wide).number(0, 8);
                data = others;
            }
        }
        extra = after;
    }
    Ok(Member {
        name: whole_name.split('\0').next().unwrap_or_default().to_owned(),
        whole_name,
        flags: record.short(8),
        method: record.short(10),
        crc: u32::try_from(record.long(16)).unwrap_or_default(),
        packed,
        size,
        attributes: u32::try_from(record.long(38)).unwrap_or_default(),
        header: signed(header).saturating_add(before),
        end: 0,
    })
}

/// `stat.filemode`: "-rw-r--r--".
fn file_mode(mode: u32) -> String {
    let kind = match mode & 0o170_000 {
        0o120_000 => 'l',
        0o140_000 => 's',
        0o100_000 => '-',
        0o060_000 => 'b',
        0o040_000 => 'd',
        0o020_000 => 'c',
        0o010_000 => 'p',
        _ => '?',
    };
    let special = [(0o4000, 's', 'S'), (0o2000, 's', 'S'), (0o1000, 't', 'T')];
    let mut out = String::from(kind);
    for (shift, (bit, both, alone)) in [6, 3, 0].into_iter().zip(special) {
        let own = mode >> shift;
        out.push(if own & 4 == 0 { '-' } else { 'r' });
        out.push(if own & 2 == 0 { '-' } else { 'w' });
        out.push(match (mode & bit != 0, own & 1 != 0) {
            (true, true) => both,
            (true, false) => alone,
            (false, true) => 'x',
            (false, false) => '-',
        });
    }
    out
}

impl Member {
    /// `repr` of Python's `ZipInfo`.
    fn shown(&self) -> String {
        let mut said = vec![format!("<ZipInfo filename={}", repr(&self.name))];
        if self.method != STORED {
            let named = METHODS.iter().find(|(method, _)| *method == self.method);
            let number = self.method.to_string();
            let method = named.map_or(number.as_str(), |(_, name)| name);
            said.push(format!("compress_type={method}"));
        }
        let (unix, dos) = (self.attributes >> 16, self.attributes & 0xffff);
        if unix != 0 {
            said.push(format!("filemode='{}'", file_mode(unix)));
        }
        if dos != 0 {
            said.push(format!("external_attr={dos:#x}"));
        }
        let directory = self.name.ends_with('/');
        if !directory || self.size != 0 {
            said.push(format!("file_size={}", self.size));
        }
        if (!directory || self.packed != 0) && (self.method != STORED || self.size != self.packed) {
            said.push(format!("compress_size={}", self.packed));
        }
        said.join(" ") + ">"
    }
}

/// Whether a file ends as a zip archive does.
pub(super) fn is_archive(file: &File, pace: &mut Pace) -> bool {
    matches!(Archive { file, pace }.end(), Ok(Some(_)))
}

/// Why the archive fails its own checks; None where it does not.
pub(super) fn fault(file: &File, pace: &mut Pace) -> Option<String> {
    let mut archive = Archive { file, pace };
    let whole = |why: String| Some(format!("not a whole zip archive: {why}"));
    let members = match archive.members() {
        Ok(members) => members,
        Err(Fault::Archive(why)) => return whole(why),
        Err(Fault::Member) => return whole(String::new()),
    };
    let mut bad: Vec<&str> = Vec::new();
    for member in &members {
        match archive.check(member) {
            Ok(()) => {}
            Err(Fault::Member) => bad.push(&member.name),
            Err(Fault::Archive(why)) => return whole(why),
        }
    }
    if bad.is_empty() {
        return None;
    }
    let more = match bad.len().checked_sub(NAMED) {
        Some(more) if more > 0 => format!(" and {more} more"),
        _ => String::new(),
    };
    let named: Vec<&str> = bad.iter().copied().take(NAMED).collect();
    Some(format!(
        "{} of its {} members damaged (CRC-32): {}{more}",
        bad.len(),
        members.len(),
        named.join(", ")
    ))
}
