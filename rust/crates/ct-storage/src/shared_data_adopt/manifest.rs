//! What a publisher published: its files, each with the proof there is of it.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::Path;

use ct_sys::exits::{Failure, reason};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, parse};
use ct_text::text::repr;

use crate::amount::total;
use crate::names;

/// The strongest proof of a file its publisher gives.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Proof {
    /// The Hugging Face Hub: git's name for the file, the SHA-1 of its content or of its LFS
    /// pointer, which holds the content's sha256.
    Git { oid: String, lfs: bool },
    /// An S3 object: the MD5 of its content, or for a multipart upload the MD5 of its parts'
    /// MD5s and their count.
    S3 { etag: String },
    /// A source that publishes neither: the file is taken as it is found.
    None,
}

/// A size as it was published.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Size {
    Unsaid,
    /// Said to be null, which no file is.
    Null,
    Bytes(i64),
}

impl Size {
    /// Whether a file of so many bytes can be the one published.
    pub(super) fn fits(self, bytes: i64) -> bool {
        match self {
            Size::Unsaid => true,
            Size::Null => false,
            Size::Bytes(own) => own == bytes,
        }
    }
}

/// One file as it was published.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Published {
    pub(super) proof: Proof,
    pub(super) size: Size,
    /// As the manifest has it, for the record.
    said: Map,
}

#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Manifest {
    pub(crate) url: String,
    pub(crate) revision: String,
    /// By their paths, plain and below the entry ([`names::text`]).
    pub(crate) files: BTreeMap<String, Published>,
    /// How many files the publication has, where these are a part of them.
    pub(crate) of: Option<i64>,
}

fn is_hex(text: &str, length: usize) -> bool {
    let digit = |byte: u8| matches!(byte, b'0'..=b'9' | b'a'..=b'f');
    text.len() == length && text.bytes().all(digit)
}

/// The count of parts an `ETag` ends in: 1 to 99999 without a zero in front.
fn is_count(text: &str) -> bool {
    text.len() <= 5
        && !text.starts_with('0')
        && !text.is_empty()
        && text.bytes().all(|b| b.is_ascii_digit())
}

fn is_etag(text: &str) -> bool {
    match text.split_once('-') {
        Some((digest, parts)) => is_hex(digest, 32) && is_count(parts),
        None => is_hex(text, 32),
    }
}

impl Published {
    /// None for what is no proof of a file.
    fn read(value: &Json) -> Option<Self> {
        let said = value.as_map()?;
        let size = match said.get("size") {
            None => Size::Unsaid,
            Some(Json::Null) => Size::Null,
            Some(size) => Size::Bytes(size.as_int().filter(|&n| n >= 0)?),
        };
        let has = |key: &str| said.contains_key(key);
        let own = said.len() - usize::from(has("size"));
        let proof = if has("oid") {
            let oid = value.get("oid").as_str().filter(|oid| is_hex(oid, 40))?;
            let lfs = value.get("lfs").as_bool()?;
            (own == 2).then(|| Proof::Git {
                oid: oid.to_owned(),
                lfs,
            })?
        } else if has("etag") {
            let etag = value.get("etag").as_str().filter(|etag| is_etag(etag))?;
            (own == 1).then(|| Proof::S3 {
                etag: etag.to_owned(),
            })?
        } else {
            (own == 0).then_some(Proof::None)?
        };
        if proof != Proof::None && !matches!(size, Size::Bytes(_)) {
            return None;
        }
        Some(Published {
            proof,
            size,
            said: said.clone(),
        })
    }

    /// The same file with the size it was found with.
    pub(super) fn of_size(&self, bytes: i64) -> Self {
        let mut found = self.clone();
        found.size = Size::Bytes(bytes);
        found.said.insert("size", bytes.into());
        found
    }

    /// What its check must find; None: anything but a fault.
    pub(super) fn expected(&self) -> Option<&str> {
        match &self.proof {
            Proof::Git { oid, .. } => Some(oid),
            Proof::S3 { etag } => Some(etag),
            Proof::None => None,
        }
    }

    pub(super) fn bytes(&self) -> i64 {
        match self.size {
            Size::Bytes(bytes) => bytes,
            Size::Unsaid | Size::Null => 0,
        }
    }
}

/// The name of Python's exception for a failed call.
fn exception(error: &io::Error) -> &'static str {
    match error.kind() {
        io::ErrorKind::NotFound => "FileNotFoundError",
        io::ErrorKind::PermissionDenied => "PermissionError",
        io::ErrorKind::IsADirectory => "IsADirectoryError",
        io::ErrorKind::NotADirectory => "NotADirectoryError",
        _ => "OSError",
    }
}

/// The name of a value's type in Python.
fn kind(value: &Json) -> &'static str {
    match value {
        Json::Null => "NoneType",
        Json::Bool(_) => "bool",
        Json::Int(_) | Json::Big(_) => "int",
        Json::Float(_) => "float",
        Json::Str(_) => "str",
        Json::List(_) => "list",
        Json::Map(_) => "dict",
    }
}

/// `document[key]`, or the exception Python has for it as `repr` shows it.
fn item<'a>(document: &'a Json, key: &str) -> Result<&'a Json, String> {
    let type_error = |why: &str| Err(format!("TypeError({})", repr(why)));
    match document {
        Json::Map(map) => map
            .get(key)
            .ok_or_else(|| format!("KeyError({})", repr(key))),
        Json::List(_) => type_error("list indices must be integers or slices, not str"),
        Json::Str(_) => type_error("string indices must be integers"),
        other => type_error(&format!("'{}' object is not subscriptable", kind(other))),
    }
}

fn is_plain(path: &str) -> bool {
    let plain = |part: &str| !matches!(part, "" | "." | "..");
    path.split('/').all(plain) && !path.contains('\0')
}

impl Manifest {
    /// The manifest of a file, or a refusal that says what of it is none.
    pub(crate) fn load(path: &Path) -> Result<Self, Failure> {
        let wrong =
            |why: String| Failure::CannotRun(format!("{}: not a manifest: {why}", path.display()));
        let bytes = fs::read(path).map_err(|error| {
            let number = error.raw_os_error().unwrap_or_default();
            wrong(format!(
                "{}({number}, {})",
                exception(&error),
                repr(&reason(&error))
            ))
        })?;
        let text = String::from_utf8(bytes).map_err(|error| wrong(error.to_string()))?;
        let document = parse(&names::from_json(&text))
            .map_err(|error| wrong(format!("JSONDecodeError({})", repr(&error.to_string()))))?;
        Manifest::read(&document).map_err(wrong)?.ok_or_else(|| {
            wrong("url, revision and files {path: {size, oid, lfs}, {size, etag} or {}}".to_owned())
        })
    }

    /// None for a document that has the parts of a manifest, and one of them wrong.
    fn read(document: &Json) -> Result<Option<Self>, String> {
        let listed = item(document, "files")?;
        let url = item(document, "url")?.as_str();
        let revision = match url {
            Some(_) => item(document, "revision")?.as_str(),
            None => None,
        };
        let Json::Map(listed) = listed else {
            let why = format!("'{}' object has no attribute 'items'", kind(listed));
            return Err(format!("AttributeError({})", repr(&why)));
        };
        let count = i64::try_from(listed.len()).unwrap_or(i64::MAX);
        let (of, whole) = match document.find("of") {
            None => (None, true),
            Some(of) => {
                let of = of.as_int().filter(|&of| of >= count);
                (of, of.is_some())
            }
        };
        let mut files = BTreeMap::new();
        for (path, value) in listed {
            let Some(published) = Published::read(value).filter(|_| is_plain(path)) else {
                return Ok(None);
            };
            files.insert(path.to_owned(), published);
        }
        let (Some(url), Some(revision)) = (url, revision) else {
            return Ok(None);
        };
        Ok((whole && !files.is_empty()).then(|| Manifest {
            url: url.to_owned(),
            revision: revision.to_owned(),
            files,
            of,
        }))
    }

    /// The manifest of some of the files, with how many the publication has where they are
    /// not all of them.
    pub(super) fn of_files(&self, files: BTreeMap<String, Published>) -> Self {
        let count = |n: usize| i64::try_from(n).unwrap_or(i64::MAX);
        let of = self.of.unwrap_or_else(|| count(self.files.len()));
        Manifest {
            url: self.url.clone(),
            revision: self.revision.clone(),
            of: (count(files.len()) < of).then_some(of),
            files,
        }
    }

    /// How many bytes the files are.
    pub(crate) fn bytes(&self) -> i64 {
        total(self.files.values().map(Published::bytes))
    }

    /// The text kept beside the ledger.
    pub(crate) fn to_text(&self) -> String {
        let files = self
            .files
            .iter()
            .map(|(path, published)| (path.as_str(), Json::Map(published.said.clone())));
        let mut document = Map::new();
        document.insert("url", self.url.as_str().into());
        document.insert("revision", self.revision.as_str().into());
        document.insert("files", Json::Map(files.collect()));
        if let Some(of) = self.of {
            document.insert("of", of.into());
        }
        names::to_json(&dumps(&Json::Map(document), Style::default())) + "\n"
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_etag_is_a_digest_with_the_count_of_its_parts() {
        let digest = "0123456789abcdef0123456789abcdef";
        for (tail, good) in [
            ("", true),
            ("-1", true),
            ("-99999", true),
            ("-0", false),
            ("-", false),
            ("-100000", false),
            ("-1-2", false),
        ] {
            assert_eq!(is_etag(&format!("{digest}{tail}")), good, "{tail}");
        }
        assert!(!is_etag(&digest.to_uppercase()));
    }
}
