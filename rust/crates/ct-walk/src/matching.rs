//! Paths by a pattern: `*`, `?` and `[...]` within a name, a name that begins with a dot only by a
//! pattern that does.

use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

use ct_sys::exits::Failure;
use ct_sys::kept;
use ct_text::text::glob_matches;

/// Whether a path is a pattern.
pub fn has_magic(path: &str) -> bool {
    path.contains(['*', '?', '['])
}

/// The names in a directory, in order, none where there is no directory by that name. One that
/// cannot be read is an error: taken for an empty one, what is judged by its files is found well.
pub fn names_in(directory: &Path) -> Result<Vec<PathBuf>, Failure> {
    match kept::listed(directory, "") {
        Err(Failure::File { error, .. }) if error.kind() == ErrorKind::NotADirectory => {
            Ok(Vec::new())
        }
        names => names,
    }
}

/// The paths a pattern matches, in order, none where there is no directory to look in; one it has to
/// list and cannot is an error, as in [`names_in`].
pub fn matching(pattern: &str) -> Result<Vec<PathBuf>, Failure> {
    let mut found = paths(pattern)?;
    found.sort_by(|one, other| one.as_os_str().cmp(other.as_os_str()));
    Ok(found)
}

fn paths(pattern: &str) -> Result<Vec<PathBuf>, Failure> {
    let there = |path: PathBuf| fs::symlink_metadata(&path).is_ok().then_some(path);
    if !has_magic(pattern) {
        return Ok(there(PathBuf::from(pattern)).into_iter().collect());
    }
    let (above, name) = split(pattern);
    let directories = if has_magic(above) {
        paths(above)?
    } else {
        vec![PathBuf::from(above)]
    };
    let mut found = Vec::new();
    for directory in directories {
        if has_magic(name) {
            named(&directory, name, &mut found)?;
        } else {
            found.extend(there(directory.join(name)));
        }
    }
    Ok(found)
}

/// The entries of a directory whose names match.
fn named(directory: &Path, pattern: &str, found: &mut Vec<PathBuf>) -> Result<(), Failure> {
    let read = if directory.as_os_str().is_empty() {
        Path::new(".")
    } else {
        directory
    };
    for own in names_in(read)? {
        let name = own.to_string_lossy();
        if (pattern.starts_with('.') || !name.starts_with('.')) && glob_matches(&name, pattern) {
            found.push(directory.join(&own));
        }
    }
    Ok(())
}

/// The directory part of a path and its last name. The directory keeps no slash at its end
/// unless it is all slashes.
fn split(path: &str) -> (&str, &str) {
    let (above, name) = path.split_at(path.rfind('/').map_or(0, |at| at + 1));
    match above.trim_end_matches('/') {
        "" => (above, name),
        above => (above, name),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_path_splits_at_its_last_slash() {
        let cut = ["a//b*", "/x", "x*", "a/*/", "//x", "/a/b/"].map(split);
        let whole = [
            ("a", "b*"),
            ("/", "x"),
            ("", "x*"),
            ("a/*", ""),
            ("//", "x"),
            ("/a/b", ""),
        ];
        assert_eq!(cut, whole);
    }

    #[test]
    fn a_directory_that_is_not_there_holds_nothing() {
        assert_eq!(matching("/nonexistent/*/x").unwrap(), Vec::<PathBuf>::new());
        assert_eq!(matching("/dev/null/*").unwrap(), Vec::<PathBuf>::new());
        assert_eq!(
            matching("/dev/nul[l]").unwrap(),
            [PathBuf::from("/dev/null")]
        );
    }
}
