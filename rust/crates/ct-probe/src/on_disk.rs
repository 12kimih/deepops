//! Functions that work on files, run in a directory beside the one the Python has.

use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{self, Write as _};
use std::os::fd::AsFd as _;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_state::{OnFailure, Store};
use ct_sys::exits::Failure;
use ct_sys::files::{self, At, Entry, Hold, Identity};
use ct_sys::mounts::{Mount, Table};
use ct_sys::procfs;
use ct_text::Json;
use ct_text::json::Map;

use super::Call;

/// The files of a directory with what each holds.
fn listing(directory: &Path) -> io::Result<Json> {
    let mut found = BTreeMap::new();
    for entry in directory.read_dir()? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        found.insert(name, Json::from(fs::read_to_string(entry.path())?));
    }
    Ok(Json::Map(found.into_iter().collect()))
}

/// The directory of a call, beside the one the Python has.
fn own(call: &Call<'_>) -> PathBuf {
    PathBuf::from(format!("{}.rust", call.text(0)))
}

pub(super) fn hold(call: &Call<'_>) -> Result<Json, Failure> {
    let path = own(call).join("a/state.json");
    let mut said = Vec::new();
    let ask = |who, said: &mut Vec<Json>| {
        files::hold(&path, who, Duration::ZERO).map(|held| match held {
            Hold::Ours(held) => {
                said.push("".into());
                Some(held)
            }
            Hold::Theirs(holder) => {
                said.push(holder.into());
                None
            }
        })
    };
    if *call.at(2) != Json::Null {
        let holder = files::hold(&path, call.text(2), Duration::ZERO)?;
        ask(call.text(1), &mut said)?;
        drop(holder);
    }
    let _held = ask(call.text(1), &mut said)?;
    let left = listing(&own(call).join("a")).map_err(|error| Failure::file(&path, error))?;
    Ok(Json::List(vec![Json::List(said), left]))
}

pub(super) fn state(call: &Call<'_>) -> Result<Json, ct_state::Error> {
    let directory = own(call).join("a");
    let path = directory.join("doc.json");
    let failed = |error| Failure::file(&path, error);
    if *call.at(1) != Json::Null {
        fs::create_dir_all(&directory).map_err(failed)?;
        files::write_atomic(&path, call.text(1), 0o600)?;
    }
    let store = Store::in_files();
    let mut said = vec![store.read(&path)?.unwrap_or(Json::Null)];
    for step in call.at(2).items() {
        let [key, value, fails, partial] =
            [0, 1, 2, 3].map(|i| step.items().get(i).unwrap_or(&Json::Null));
        let on_failure = if partial.truthy() {
            OnFailure::Keep
        } else {
            OnFailure::Forget
        };
        let changed = store.change(&path, 0o600, "cluster-bot", on_failure, |document| {
            document.insert(key.text(), value.clone());
            if fails.truthy() {
                return Err(ct_state::Error::Config("stopped".to_owned()));
            }
            Ok(())
        });
        said.push(match changed {
            Ok(()) => "changed".into(),
            Err(error) => error.to_string().into(),
        });
    }
    let left = if directory.exists() {
        listing(&directory).map_err(failed)?
    } else {
        Json::Map(Map::new())
    };
    Ok(Json::List(vec![Json::List(said), left]))
}

pub(super) fn rename_seen(call: &Call<'_>) -> io::Result<Json> {
    let base = own(call);
    let (from, to) = (base.join("from"), base.join("to"));
    fs::create_dir_all(&from)?;
    fs::create_dir(&to)?;
    let entry = from.join("x");
    let write = |text| files::write_atomic(&entry, text, 0o600).map_err(io::Error::other);
    write("seen")?;
    let (source, target) = (File::open(&from)?, File::open(&to)?);
    let source_entry = At {
        directory: source.as_fd(),
        name: Path::new("x"),
    };
    let target_entry = At {
        directory: target.as_fd(),
        name: Path::new("y"),
    };
    let seen = Entry::hold(source_entry)?;
    let identity = Identity::from(&seen.metadata()?);
    if call.on(1) || call.on(2) {
        fs::remove_file(&entry)?;
    }
    if call.on(1) {
        write("another")?;
    }
    let moved = match files::rename_seen(source_entry, target_entry, identity) {
        Ok(moved) => moved.into(),
        Err(error) => ct_sys::exits::reason(&error).into(),
    };
    Ok(Json::List(vec![moved, listing(&from)?, listing(&to)?]))
}

/// What a path is on, by links made here and the mounts of a made-up table.
pub(super) fn mount_at(call: &Call<'_>) -> io::Result<Json> {
    let directory = own(call);
    let top = directory.join("a");
    fs::create_dir_all(top.join("p/q"))?;
    let shown = top.to_string_lossy();
    let put = |text: &str| text.replace('@', &shown);
    for link in call.at(1).items() {
        let link: Vec<&str> = link.items().iter().map(Json::text).collect();
        let [name, target] = link.as_slice() else {
            continue;
        };
        let name = top.join(name);
        if fs::symlink_metadata(&name).is_err() {
            symlink(put(target), &name)?;
        }
    }
    let mounts = (2..).zip(call.at(2).items()).map(|(n, mount)| {
        let mount: Vec<&str> = mount.items().iter().map(Json::text).collect();
        let (name, kind) = (mount.first().unwrap_or(&""), mount.get(1).unwrap_or(&""));
        format!("{n} 1 0:{n} / {shown}/{name} rw shared:{n} - {kind} x rw\n")
    });
    let table: String = std::iter::once("1 0 8:1 / / rw - xfs /dev/a rw\n".to_owned())
        .chain(mounts)
        .collect();
    let (table, path) = (Table::of(table.as_bytes()), put(call.text(3)));
    let found = table.at(Path::new(&path));
    let named = |path: &Path| {
        let name = path.to_string_lossy().replace(&*shown, "@");
        let name = name.replace(&*directory.to_string_lossy(), "%");
        // A way that leads above the directory names it again.
        let base = directory.file_name().unwrap_or_default();
        name.replace(&*base.to_string_lossy(), "own")
    };
    let mount = found.mount.as_ref();
    let below = table.below(Path::new(&path));
    let mut below: Vec<String> = below.iter().map(|share| named(share)).collect();
    below.sort();
    Ok(Json::List(vec![
        named(&found.place).into(),
        named(mount.map_or(Path::new(""), |mount| &mount.point)).into(),
        mount.is_some_and(Mount::is_share).into(),
        Json::List(below.into_iter().map(Json::from).collect()),
    ]))
}

/// What procfs reads in a file of a process, whatever its bytes.
pub(super) fn process(call: &Call<'_>) -> io::Result<Json> {
    let root = own(call);
    let directory = root.join("7");
    fs::create_dir_all(&directory)?;
    let bytes: Vec<u8> = call
        .text(1)
        .chars()
        .filter_map(|c| u8::try_from(c).ok())
        .collect();
    File::create(directory.join("comm"))?.write_all(&bytes)?;
    let text = procfs::read(&directory.join("comm")).unwrap_or_default();
    let lines = procfs::lines(&text).map(Json::from).collect();
    Ok(Json::List(vec![
        text.as_str().into(),
        Json::List(lines),
        procfs::field(&text, "Name").into(),
        procfs::field(&text, "Uid").into(),
        procfs::uid(&text).into(),
        procfs::comm(&root, 7).into(),
        procfs::comm(&root, 8).into(),
    ]))
}
