//! The paths the processes of the host use, read once for a whole run.

use std::fs;
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;

use ct_sys::exits::Failure;
use ct_text::text::all_digits;

use super::links::resolved;

/// A path a process uses: its working or root directory, a file it holds open or has mapped.
pub(super) struct Used {
    pid: i64,
    path: Vec<u8>,
}

/// Every process's paths as /proc names them (every link resolved), read once for a whole run.
pub(super) fn paths_in_use() -> Result<Vec<Used>, Failure> {
    let mut found = Vec::new();
    let failed = |error| Failure::file("/proc", error);
    for entry in fs::read_dir("/proc").map_err(failed)? {
        let name = entry.map_err(failed)?.file_name();
        let Some(pid) = name.to_str().filter(|name| all_digits(name)) else {
            continue;
        };
        let own = Path::new("/proc").join(pid);
        let Ok(pid) = pid.parse() else { continue };
        let mut add = |path: &[u8]| {
            let path = path.strip_suffix(b" (deleted)").unwrap_or(path);
            if path.starts_with(b"/") {
                let path = path.to_owned();
                found.push(Used { pid, path });
            }
        };
        // What went meanwhile, or cannot be read, uses nothing that can be told.
        let files = fs::read_dir(own.join("fd")).into_iter().flatten();
        let links = [own.join("cwd"), own.join("root")]
            .into_iter()
            .chain(files.filter_map(Result::ok).map(|file| file.path()));
        for target in links.filter_map(|link| fs::read_link(link).ok()) {
            add(target.as_os_str().as_bytes());
        }
        let maps = fs::read(own.join("maps")).unwrap_or_default();
        for line in maps.split(|&byte| byte == b'\n') {
            // address, permissions, offset, device, inode, then the path to the line's end.
            let mut rest = line;
            for _ in 0..5 {
                let end = rest
                    .iter()
                    .position(|&byte| byte == b' ')
                    .unwrap_or(rest.len());
                rest = rest.get(end..).unwrap_or_default().trim_ascii_start();
            }
            add(rest);
        }
    }
    Ok(found)
}

/// The processes that use a path or anything below it.
pub(super) fn users(path: &Path, used: &[Used]) -> Vec<i64> {
    let real = resolved(path);
    let top = real.as_os_str().as_bytes();
    let within = |used: &&Used| {
        let rest = used.path.strip_prefix(top);
        rest.is_some_and(|rest| rest.is_empty() || rest.starts_with(b"/") || top == b"/")
    };
    let mut pids: Vec<i64> = used.iter().filter(within).map(|used| used.pid).collect();
    pids.sort_unstable();
    pids.dedup();
    pids
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_process_uses_what_is_at_or_below_a_path_and_nothing_beside_it() {
        let used = [
            Used {
                pid: 9,
                path: b"/nowhere/.local/lib/a.so".to_vec(),
            },
            Used {
                pid: 7,
                path: b"/nowhere/.local".to_vec(),
            },
            Used {
                pid: 9,
                path: b"/nowhere/.local/x".to_vec(),
            },
            Used {
                pid: 8,
                path: b"/nowhere/.locals".to_vec(),
            },
        ];
        assert_eq!(users(Path::new("/nowhere/.local"), &used), [7, 9]);
        assert_eq!(users(Path::new("/nowhere/.loc"), &used), [0; 0]);
    }
}
