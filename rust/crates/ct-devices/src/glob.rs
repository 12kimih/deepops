//! Paths by a pattern, as `glob.glob` finds them: `*`, `?` and `[...]` within a name, a name that
//! begins with a dot only by a pattern that does.

use std::fs;
use std::path::{Path, PathBuf};

use ct_text::text::glob_matches;

/// Whether a path is a pattern.
pub(crate) fn has_magic(path: &str) -> bool {
    path.contains(['*', '?', '['])
}

/// A path as a pattern that matches it alone, as `glob.escape` writes it.
pub(crate) fn escaped(path: &str) -> String {
    let mut out = String::new();
    for c in path.chars() {
        if matches!(c, '*' | '?' | '[') {
            out.extend(['[', c, ']']);
        } else {
            out.push(c);
        }
    }
    out
}

/// What a pattern matches, in no order; a directory that cannot be read has nothing.
pub(crate) fn glob(pattern: &str) -> Vec<PathBuf> {
    if !has_magic(pattern) {
        let there = fs::symlink_metadata(pattern).is_ok();
        return there.then(|| PathBuf::from(pattern)).into_iter().collect();
    }
    let (above, name) = split(pattern);
    let directories = if has_magic(above) {
        let mut found = glob(above);
        found.retain(|path| path.is_dir());
        found
    } else {
        vec![PathBuf::from(above)]
    };
    let within = |directory: PathBuf| {
        if has_magic(name) {
            named(&directory, name)
        } else {
            let path = directory.join(name);
            let there = if name.is_empty() {
                directory.is_dir()
            } else {
                fs::symlink_metadata(&path).is_ok()
            };
            there.then_some(path).into_iter().collect()
        }
    };
    directories.into_iter().flat_map(within).collect()
}

/// The entries of a directory whose names match.
fn named(directory: &Path, pattern: &str) -> Vec<PathBuf> {
    let read = if directory.as_os_str().is_empty() {
        Path::new(".")
    } else {
        directory
    };
    let entries = fs::read_dir(read).into_iter().flatten();
    entries
        .map_while(Result::ok)
        .map(|entry| entry.file_name())
        .filter(|name| {
            let name = name.to_string_lossy();
            (pattern.starts_with('.') || !name.starts_with('.')) && glob_matches(&name, pattern)
        })
        .map(|name| directory.join(name))
        .collect()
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
        assert_eq!(split("a//b*"), ("a", "b*"));
        assert_eq!(split("/x"), ("/", "x"));
        assert_eq!(split("x*"), ("", "x*"));
        assert_eq!(split("a/*/"), ("a/*", ""));
    }
}
