//! The state a program keeps in a file, between its runs.
//!
//! A file that is there and cannot be read is never taken for none: what it holds would be
//! written over by the run's next save.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use ct_text::Json;
use ct_text::json::{self, Map};
use ct_text::text::of_file;
use nix::errno::Errno;

use crate::exits::{Failure, Worded, reason};
use crate::{files, output};

/// Who asks for a state.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reader {
    /// One that only reads: a damaged file is said and left as it is.
    Passing,
    /// One that writes the file after (it has its lock, or no other writes it): a damaged one is
    /// set aside first.
    Holding,
}

impl Reader {
    pub fn holding(holds: bool) -> Self {
        if holds {
            Reader::Holding
        } else {
            Reader::Passing
        }
    }
}

/// The object in a program's state file; None where it has none: no file yet, or a damaged one
/// (no JSON, or no object), which is said with what the run does then. One that cannot be read (an
/// I/O error, no permission) is a failure.
pub fn read(path: &Path, who: &str, then: &str, reader: Reader) -> Result<Option<Map>, Failure> {
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(Failure::file(path, error)),
    };
    let why = match object(bytes) {
        Ok(state) => return Ok(Some(state)),
        Err(why) => why,
    };
    damaged(path, who, &why, then, reader)?;
    Ok(None)
}

/// The object in a state file without which people would be told or billed again; None where there
/// is no file. A damaged one is a failure too: it stays as it is, and is refused until a person
/// puts it back or, with nothing to put back, moves it away.
pub fn read_whole(path: &Path) -> Result<Option<Map>, Failure> {
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(Failure::file(path, error)),
    };
    let refused = |why| {
        let file = path.display();
        let words = format!(
            "{why}; left as it is, and refused until it is put back or, to begin without it, \
             moved: mv {file} {file}.bad"
        );
        let code = Errno::EBADMSG as i32;
        Failure::file(path, io::Error::other(Worded { code, words }))
    };
    object(bytes).map(Some).map_err(refused)
}

/// The object in the bytes of a state file, or why it is damaged.
pub fn object(bytes: Vec<u8>) -> Result<Map, String> {
    let text = of_file(bytes).map_err(|error| format!("not JSON ({error})"))?;
    match json::parse(&text) {
        Ok(Json::Map(state)) => Ok(state),
        Ok(_) => Err("not a JSON object".to_owned()),
        Err(error) => Err(format!("not JSON ({error})")),
    }
}

/// Says that a program's state file is damaged and what the run does then; the one that holds the
/// file sets it aside first.
pub fn damaged(
    path: &Path,
    who: &str,
    why: &str,
    then: &str,
    reader: Reader,
) -> Result<(), Failure> {
    let aside = match reader {
        Reader::Passing => String::new(),
        Reader::Holding => format!("; set aside as {}", files::set_aside(path)?.display()),
    };
    let path = path.display();
    output::say(&format!("{who}: {path}: {why}{aside}, {then}"));
    Ok(())
}

/// Whether a state may be written over.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Leave {
    Write,
    /// It is there and could not be read: it stays as it is.
    Keep,
}

/// [`read`] for the one that holds the file and whose work goes on without it: a file that cannot
/// be read is said, and is not to be written.
pub fn take(path: &Path, who: &str, then: &str) -> Result<(Map, Leave), Failure> {
    match read(path, who, then, Reader::Holding) {
        Ok(state) => Ok((state.unwrap_or_default(), Leave::Write)),
        Err(Failure::File { error, .. }) => {
            let (path, why) = (path.display(), reason(&error));
            output::say(&format!(
                "{who}: {path}: {why}; left as it is and not written, {then}"
            ));
            Ok((Map::new(), Leave::Keep))
        }
        Err(other) => Err(other),
    }
}

/// The names in a directory that end so, sorted, none where there is no directory. One that
/// cannot be read is a failure, not an empty one.
pub fn listed(directory: &Path, suffix: &str) -> Result<Vec<PathBuf>, Failure> {
    let failed = |error| Failure::file(directory, error);
    let entries = match fs::read_dir(directory) {
        Ok(entries) => entries,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(error) => return Err(failed(error)),
    };
    let mut names = Vec::new();
    for entry in entries {
        let name = entry.map_err(failed)?.file_name();
        if name.as_encoded_bytes().ends_with(suffix.as_bytes()) {
            names.push(PathBuf::from(name));
        }
    }
    names.sort();
    Ok(names)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_state_that_cannot_be_read_is_not_none_and_a_damaged_one_stays() {
        let directory = std::env::temp_dir().join(format!("ct-sys-kept-{}", std::process::id()));
        fs::create_dir_all(directory.join("unread.json")).unwrap();
        let read = |name: &str, reader| read(&directory.join(name), "x", "afresh", reader);
        assert!(read("none.json", Reader::Holding).unwrap().is_none());
        let unread = read("unread.json", Reader::Holding).unwrap_err();
        assert!(matches!(unread, Failure::File { .. }));
        let (state, leave) = take(&directory.join("unread.json"), "x", "afresh").unwrap();
        assert!(state.is_empty() && leave == Leave::Keep);
        assert!(read_whole(&directory.join("none.json")).unwrap().is_none());
        for damaged in ["{", "[1]", "\u{0}"] {
            files::write_atomic(&directory.join("s.json"), damaged, 0o600).unwrap();
            let refused = read_whole(&directory.join("s.json")).unwrap_err();
            assert!(refused.to_string().contains("s.json.bad"), "{refused}");
            assert!(read("s.json", Reader::Passing).unwrap().is_none());
            assert_eq!(
                fs::read(directory.join("s.json")).unwrap(),
                damaged.as_bytes()
            );
        }
        assert!(read("s.json", Reader::Holding).unwrap().is_none());
        assert!(!directory.join("s.json").exists());
        let names = listed(&directory, ".json").unwrap();
        assert_eq!(names, [PathBuf::from("unread.json")]);
        let none = listed(&directory.join("none"), ".json").unwrap();
        assert_eq!(none, Vec::<PathBuf>::new());
        fs::remove_dir_all(&directory).unwrap();
    }
}
