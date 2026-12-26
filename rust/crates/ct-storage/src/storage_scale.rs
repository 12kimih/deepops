//! IBM Storage Scale's machine-readable output (the -Y option of its mm* commands).
//!
//! Every listing prints records apart by colons: for each kind one HEADER line that names the
//! fields, then a line an item, each value percent-encoded. The first fields are the command,
//! the kind, then HEADER or the record's version.

use ct_text::number;
use ct_text::text::{lines, repr, strip};
use indexmap::IndexMap;

/// A listing nobody can read, in one line.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub struct Error(String);

/// The fields of a record by the names of its header.
type Record = IndexMap<String, String>;

/// The records of a listing. One whose kind had no header yet is refused.
pub fn records(text: &str) -> Result<Vec<Record>, Error> {
    let mut headers: Vec<Vec<&str>> = Vec::new();
    let mut out = Vec::new();
    for line in lines(text) {
        if strip(line).is_empty() {
            continue;
        }
        let fields: Vec<&str> = line.split(':').collect();
        let [command, kind, mark, ..] = fields.as_slice() else {
            return Err(Error(format!("not a -Y record: {}", repr(line))));
        };
        let same = |header: &Vec<&str>| header.starts_with(&[command, kind]);
        if *mark == "HEADER" {
            headers.retain(|header| !same(header));
            headers.push(fields);
            continue;
        }
        let Some(names) = headers.iter().find(|header| same(header)) else {
            return Err(Error(format!(
                "a -Y record before its HEADER line: {}",
                repr(line)
            )));
        };
        let named = names
            .iter()
            .zip(&fields)
            .filter(|(name, _)| !name.is_empty());
        out.push(
            named
                .map(|(name, value)| ((*name).to_owned(), unquoted(value)))
                .collect(),
        );
    }
    Ok(out)
}

/// `urllib.parse.unquote`: a percent sign that starts no byte stays, and what is no UTF-8 is
/// replaced.
fn unquoted(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    let mut octets = Vec::new();
    let mut rest = value;
    while let Some(first) = rest.chars().next() {
        let digits = rest.strip_prefix('%').and_then(|tail| tail.get(..2));
        let octet = digits
            .filter(|digits| digits.bytes().all(|b| b.is_ascii_hexdigit()))
            .and_then(|digits| u8::from_str_radix(digits, 16).ok());
        let length = if let Some(octet) = octet {
            octets.push(octet);
            3
        } else {
            let mut plain = [0; 4];
            octets.extend_from_slice(first.encode_utf8(&mut plain).as_bytes());
            first.len_utf8()
        };
        rest = rest.get(length..).unwrap_or_default();
    }
    out.push_str(&String::from_utf8_lossy(&octets));
    out
}

fn field<'r>(record: &'r Record, name: &str) -> &'r str {
    record.get(name).map_or("", String::as_str)
}

/// A figure, an empty one as 0.
fn figure(value: &str) -> Result<i64, Error> {
    if value.is_empty() {
        return Ok(0);
    }
    number::parse_int(value).ok_or_else(|| {
        Error(format!(
            "invalid literal for int() with base 10: {}",
            repr(value)
        ))
    })
}

/// A fileset of a file system.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fileset {
    /// Linked or Unlinked.
    pub status: String,
    /// "" while it is unlinked.
    pub path: String,
    pub inode_space: i64,
    /// It is an independent fileset, with an inode space of its own.
    pub inode_space_owner: bool,
    pub max_inodes: i64,
    pub alloc_inodes: i64,
    pub comment: String,
}

/// The filesets `mmlsfileset DEVICE -L -Y` lists, by name.
pub fn filesets(text: &str) -> Result<IndexMap<String, Fileset>, Error> {
    let mut out = IndexMap::new();
    for record in records(text)? {
        let Some(name) = record.get("filesetName") else {
            continue;
        };
        let path = field(&record, "path");
        let fileset = Fileset {
            status: field(&record, "status").to_owned(),
            path: if matches!(path, "-" | "--") { "" } else { path }.to_owned(),
            inode_space: figure(field(&record, "inodeSpace"))?,
            inode_space_owner: field(&record, "isInodeSpaceOwner") == "1",
            max_inodes: figure(field(&record, "maxInodes"))?,
            alloc_inodes: figure(field(&record, "allocInodes"))?,
            comment: field(&record, "comment").to_owned(),
        };
        out.insert(name.clone(), fileset);
    }
    Ok(out)
}

/// The limits of a fileset in bytes, 0 for none.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FilesetQuota {
    pub block_soft: i64,
    pub block_hard: i64,
}

/// The limits `mmlsquota -j FILESET -Y DEVICE` prints, which counts in KiB.
pub fn fileset_quota(text: &str) -> Result<FilesetQuota, Error> {
    let records = records(text)?;
    let Some(record) = records
        .iter()
        .find(|record| field(record, "quotaType") == "FILESET")
    else {
        return Err(Error(
            "no FILESET record in the mmlsquota output".to_owned(),
        ));
    };
    Ok(FilesetQuota {
        block_soft: figure(field(record, "blockQuota"))?.saturating_mul(1024),
        block_hard: figure(field(record, "blockLimit"))?.saturating_mul(1024),
    })
}

/// The attributes `mmlsfs DEVICE ... -Y` prints, by their field name.
pub fn filesystem_attributes(text: &str) -> Result<IndexMap<String, String>, Error> {
    let mut out = IndexMap::new();
    for record in records(text)? {
        let name = field(&record, "fieldName");
        if !name.is_empty() {
            out.insert(name.to_owned(), field(&record, "data").to_owned());
        }
    }
    Ok(out)
}

/// What a user holds and may hold: blocks in KiB, a limit of 0 for none.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UserQuota {
    pub block_usage: i64,
    pub block_quota: i64,
    pub block_limit: i64,
    pub files_usage: i64,
    pub files_quota: i64,
    pub files_limit: i64,
    /// Where the limits come from: "e" set for the user, "`d_fsys`" the file system's defaults,
    /// "i" none.
    pub remarks: String,
}

const USER_FIELDS: [&str; 6] = [
    "blockUsage",
    "blockQuota",
    "blockLimit",
    "filesUsage",
    "filesQuota",
    "filesLimit",
];

/// The users `mmrepquota -u -n -Y DEVICE` lists, by name or number. A record without one of the
/// figures is refused: a limit read as none would be set again on every run.
pub fn user_quotas(text: &str) -> Result<IndexMap<String, UserQuota>, Error> {
    let mut out = IndexMap::new();
    for record in records(text)? {
        if field(&record, "quotaType") != "USR" {
            continue;
        }
        let missing: Vec<&str> = USER_FIELDS
            .into_iter()
            .filter(|&name| !record.contains_key(name))
            .collect();
        if !missing.is_empty() {
            return Err(Error(format!(
                "an mmrepquota user record without {}",
                missing.join(", ")
            )));
        }
        let name = match field(&record, "name") {
            "" => field(&record, "id"),
            name => name,
        };
        if name.is_empty() {
            continue;
        }
        let quota = UserQuota {
            block_usage: figure(field(&record, "blockUsage"))?,
            block_quota: figure(field(&record, "blockQuota"))?,
            block_limit: figure(field(&record, "blockLimit"))?,
            files_usage: figure(field(&record, "filesUsage"))?,
            files_quota: figure(field(&record, "filesQuota"))?,
            files_limit: figure(field(&record, "filesLimit"))?,
            remarks: field(&record, "remarks").to_owned(),
        };
        out.insert(name.to_owned(), quota);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_is_decoded_as_python_does() {
        let said = ["%2Fgpfs%2ffs1", "a%zz%4", "%EC%9D%B4 %ff", "%", "학%3A습"].map(unquoted);
        assert_eq!(said, ["/gpfs/fs1", "a%zz%4", "이 \u{fffd}", "%", "학:습"]);
    }

    #[test]
    fn an_unlinked_fileset_has_no_path() {
        let text = "mmlsfileset::HEADER:version:filesetName:status:path:inodeSpace:isInodeSpaceOwner:\n\
                    mmlsfileset::0:1:apps:Linked:%2Fg%2Fapps:1:1:\nmmlsfileset::0:1:old:Unlinked:--:0:0:\n";
        let found = filesets(text).unwrap();
        let shown: Vec<_> = found
            .iter()
            .map(|(name, f)| (name.as_str(), f.path.as_str(), f.inode_space_owner))
            .collect();
        assert_eq!(shown, [("apps", "/g/apps", true), ("old", "", false)]);
    }

    #[test]
    fn a_fileset_without_a_record_is_no_limit_of_none() {
        let head = "mmlsquota:fileset:HEADER:version:quotaType:blockQuota:blockLimit:\n";
        assert!(fileset_quota(head).is_err());
        let limits = fileset_quota(&format!("{head}mmlsquota:fileset:0:1:FILESET:5:7:\n"));
        let expected = FilesetQuota {
            block_soft: 5120,
            block_hard: 7168,
        };
        assert_eq!(limits, Ok(expected));
    }
}
