//! The host under a window: its commands, its login sessions and its SSH server.

use std::collections::BTreeMap;
use std::fs;
use std::io::{self, Read as _, Write as _};
use std::net::{TcpStream, ToSocketAddrs as _};
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ct_site::Site;
use ct_site::people::People;
use ct_slurm::cgroup::{Place, classify};
use ct_sys::exits::Failure;
use ct_sys::proc::{Call, Done, outcome};
use ct_sys::{accounts, procfs};
use ct_text::number::parse_int;
use ct_text::text::{lines, strip, words};
use nix::errno::Errno;
use nix::sys::signal::{Signal, kill};
use nix::unistd::Pid;

use super::run::Leave;

const TIMEOUT: Duration = Duration::from_secs(120);
/// For what only looks.
const SHORT: Duration = Duration::from_mins(1);
const GREETING: Duration = Duration::from_secs(10);
/// The cgroups of the people logged in.
const SESSIONS: &str = "/sys/fs/cgroup/user.slice";

/// The outcome of a command that takes something: a job, a session, the cluster for longer.
pub(super) fn taking(_: &Leave, argv: &[&str]) -> Done {
    command(argv)
}

/// The outcome of a command that opens the cluster, or clears what was left.
pub(super) fn command(argv: &[&str]) -> Done {
    outcome(Call::new(argv.iter().copied(), TIMEOUT))
}

/// The outcome of one that only looks.
pub(super) fn look(argv: &[&str]) -> Done {
    outcome(Call::new(argv.iter().copied(), SHORT))
}

pub(super) fn people() -> People {
    People::of_host(&Site::load())
}

/// The account whose login session this run is in: it is never ended by the run it carries. None
/// for a system unit's run.
pub(super) fn own_user() -> Option<u32> {
    let cgroup = procfs::read(Path::new("/proc/self/cgroup"))?;
    let (_, after) = cgroup.split_once("/user-")?;
    let (uid, _) = after.split_once(".slice")?;
    uid.parse().ok()
}

/// Everyone with a session or a manager; None when loginctl does not answer: unknown, never
/// nobody.
pub(super) fn logged_in() -> Option<Vec<(u32, String)>> {
    let done = look(&["loginctl", "list-users", "--no-legend"]);
    if done.status != 0 {
        return None;
    }
    let user = |line: &str| match words(line).as_slice() {
        [uid, login, ..] => Some((uid.parse().ok()?, (*login).to_owned())),
        _ => None,
    };
    Some(lines(&done.stdout).into_iter().filter_map(user).collect())
}

/// A cgroup of processes, by its inode: one opened later is another, or has the same name with
/// another inode.
#[derive(Debug, Clone)]
pub(super) struct Group {
    path: PathBuf,
    inode: u64,
}

/// The login sessions and the manager of an account now.
pub(super) fn sessions(uid: u32) -> Vec<Group> {
    let slice = Path::new(SESSIONS).join(format!("user-{uid}.slice"));
    let entries = fs::read_dir(slice).into_iter().flatten().flatten();
    let group = |entry: fs::DirEntry| {
        let found = entry.path().symlink_metadata().ok()?;
        found.is_dir().then(|| Group {
            path: entry.path(),
            inode: found.ino(),
        })
    };
    entries.filter_map(group).collect()
}

impl Group {
    fn still_is(&self) -> bool {
        fs::metadata(&self.path).is_ok_and(|now| now.ino() == self.inode)
    }

    /// Whether it holds a process.
    pub(super) fn is_populated(&self) -> bool {
        let events = fs::read_to_string(self.path.join("cgroup.events"));
        self.still_is() && events.is_ok_and(|events| events.contains("populated 1"))
    }

    /// Tells every process in it to end. What has gone meanwhile has ended; what still stands is
    /// seen by [`Group::is_populated`].
    pub(super) fn end(&self, _: &Leave) {
        if self.still_is() {
            _ = terminate(&self.path);
        }
    }

    /// Has the kernel kill all in it at once, one just forked included.
    pub(super) fn kill(&self, _: &Leave) {
        if self.still_is() {
            // The kernel's own file, never replaced.
            let kill = fs::File::options()
                .write(true)
                .open(self.path.join("cgroup.kill"));
            _ = kill.and_then(|mut kill| kill.write_all(b"1"));
        }
    }
}

fn terminate(group: &Path) -> io::Result<()> {
    for pid in words(&fs::read_to_string(group.join("cgroup.procs"))?) {
        let Ok(pid) = pid.parse() else { continue };
        match kill(Pid::from_raw(pid), Signal::SIGTERM) {
            Ok(()) | Err(Errno::ESRCH) => {}
            Err(error) => return Err(error.into()),
        }
    }
    for below in fs::read_dir(group)?.flatten() {
        if below.file_type().is_ok_and(|kind| kind.is_dir()) {
            terminate(&below.path())?;
        }
    }
    Ok(())
}

/// Whether an account's systemd manager is failed: one given less time to stop than its processes
/// took is left so by the end of its sessions.
pub(super) fn manager_failed(uid: u32) -> bool {
    let unit = format!("user@{uid}.service");
    strip(&command(&["systemctl", "is-failed", &unit]).stdout) == "failed"
}

/// How many processes of each person run in no login session and no Slurm job: a cron job's, a
/// per-user server's. Ending the sessions does not end them.
pub(super) fn outside_sessions(
    people: &People,
    excluded: &[String],
) -> Result<BTreeMap<String, usize>, Failure> {
    let root = Path::new("/proc");
    let mut found = BTreeMap::new();
    for pid in procfs::pids(root).map_err(|error| Failure::file(root, error))? {
        let read = |name: &str| procfs::read(&root.join(pid.to_string()).join(name));
        // One that has gone meanwhile is nobody's.
        let (Some(cgroup), Some(status)) = (read("cgroup"), read("status")) else {
            continue;
        };
        let uid = procfs::uid(&status).unwrap_or(0);
        let in_session = || {
            let mut users = cgroup.split("/user-").skip(1);
            users.any(|rest| {
                let rest = rest.trim_start_matches(|c: char| c.is_ascii_digit());
                rest.starts_with(".slice")
            })
        };
        if !people.is_person(uid) || classify(&cgroup) != Place::Outside || in_session() {
            continue;
        }
        let account = u32::try_from(uid).ok().and_then(accounts::by_uid);
        if let Some(login) = account.map(|account| account.name)
            && !excluded.contains(&login)
        {
            *found.entry(login).or_insert(0) += 1;
        }
    }
    Ok(found)
}

/// The addresses the SSH server takes a port on, by its own settings: a port may be open at one
/// address alone, so the loopback answers for none of the others. A wildcard is asked at the
/// loopback.
pub(super) fn sshd_addresses(port: i64) -> Vec<String> {
    let done = look(&["sshd", "-T"]);
    if done.status != 0 {
        return Vec::new();
    }
    let address = |line: &str| {
        let (address, at) = line.strip_prefix("listenaddress ")?.rsplit_once(':')?;
        let address = address.strip_prefix('[').unwrap_or(address);
        let address = address.strip_suffix(']').unwrap_or(address);
        let plain = !address.is_empty() && !address.contains([']', ' ']);
        let own = plain && at.bytes().all(|b| b.is_ascii_digit()) && parse_int(at) == Some(port);
        own.then(|| match address {
            "0.0.0.0" => "127.0.0.1".to_owned(),
            "::" => "::1".to_owned(),
            address => address.to_owned(),
        })
    };
    lines(&done.stdout)
        .into_iter()
        .filter_map(address)
        .collect()
}

/// Whether an SSH server answers there, by its greeting: no login is tried, so nothing counts it
/// as a failed one.
pub(super) fn greets(address: &str, port: i64) -> bool {
    let Ok(port) = u16::try_from(port) else {
        return false;
    };
    let mut places = (address, port).to_socket_addrs().into_iter().flatten();
    let connected = places.find_map(|place| TcpStream::connect_timeout(&place, GREETING).ok());
    let Some(mut server) = connected else {
        return false;
    };
    let mut greeting = [0; 64];
    let read = server
        .set_read_timeout(Some(GREETING))
        .and_then(|()| server.read(&mut greeting));
    read.is_ok_and(|read| {
        greeting
            .iter()
            .take(read)
            .copied()
            .collect::<Vec<u8>>()
            .starts_with(b"SSH-")
    })
}

/// The key file of a login, None for one nobody has.
pub(super) fn keys_of(login: &str) -> Option<PathBuf> {
    let home = accounts::by_name(login)?.dir;
    Some(home.join(".ssh/authorized_keys"))
}

/// Whether a login can read a file, as itself: so sshd reads a person's keys.
pub(super) fn is_readable_as(login: &str, path: &Path) -> bool {
    let path = path.to_string_lossy();
    look(&["runuser", "-u", login, "--", "test", "-r", &path]).status == 0
}

/// A path's inode as a new session of a login sees it (su, as root: the interactive session stack a
/// login passes, with the plain shell so that nothing of the person's runs).
pub(super) fn inode_as(login: &str, path: &str) -> Option<u64> {
    let asked = format!("stat -c %i {}", quoted(path));
    let done = look(&["su", "-s", "/bin/sh", login, "-c", &asked]);
    let inode = strip(&done.stdout).parse().ok();
    inode.filter(|_| done.status == 0)
}

/// A word a shell takes as it is (`shlex.quote`).
fn quoted(word: &str) -> String {
    let plain = |c: char| c.is_ascii_alphanumeric() || "@%+=:,./-_".contains(c);
    if !word.is_empty() && word.chars().all(plain) {
        word.to_owned()
    } else {
        format!("'{}'", word.replace('\'', "'\"'\"'"))
    }
}
