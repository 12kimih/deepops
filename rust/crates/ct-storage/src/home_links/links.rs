//! Where a path leads once every link is followed.

use std::collections::HashMap;
use std::fs;
use std::path::{Component, Path, PathBuf};

/// `os.path.realpath` of an absolute path: every link followed, as far as there is something.
pub(super) fn resolved(path: &Path) -> PathBuf {
    let mut seen = HashMap::new();
    let rest = path.components().skip(1).collect::<PathBuf>();
    follow(PathBuf::from("/"), &rest, &mut seen).0
}

/// Goes on from a path without links by the names of `rest`; false where links go round, and
/// what is left then stands as it is. `seen` keeps where each link leads, None while it is
/// followed.
fn follow(
    mut path: PathBuf,
    rest: &Path,
    seen: &mut HashMap<PathBuf, Option<PathBuf>>,
) -> (PathBuf, bool) {
    let mut names = rest.components();
    while let Some(name) = names.next() {
        match name {
            Component::RootDir => path = PathBuf::from("/"),
            Component::ParentDir => _ = path.pop(),
            Component::CurDir | Component::Prefix(_) => {}
            Component::Normal(name) => {
                let next = path.join(name);
                let Ok(target) = fs::read_link(&next) else {
                    path = next;
                    continue;
                };
                match seen.get(&next) {
                    Some(Some(known)) => path.clone_from(known),
                    Some(None) => return (next.join(names.as_path()), false),
                    None => {
                        seen.insert(next.clone(), None);
                        let (led, whole) = follow(path, &target, seen);
                        if !whole {
                            return (led.join(names.as_path()), false);
                        }
                        seen.insert(next, Some(led.clone()));
                        path = led;
                    }
                }
            }
        }
    }
    (path, true)
}
