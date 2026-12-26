//! The kernel's files about processes (proc(5)), read in the one way that a process cannot use
//! against the reader.
//!
//! A process chooses its name, and with it bytes of its comm, stat, status and cmdline. The
//! kernel cuts a name at 15 bytes, wherever that falls, so it may be no UTF-8; and it may hold
//! what other readers take for a line's end (a vertical tab), but never a newline in status:
//! only there does a line end.

use std::fs::{self, File};
use std::io::{self, Read as _};
use std::os::unix::ffi::OsStrExt as _;
use std::path::Path;

use ct_text::number::parse_int;
use ct_text::text::{all_digits, strip, words};
use nix::fcntl::OFlag;
use rustix::io::Errno;
use rustix::process::{Pid, PidfdFlags, Signal, pidfd_open, pidfd_send_signal};

/// What most of the kernel's files fit in.
const PAGE: usize = 4096;

/// A file's text, a byte that is no UTF-8 replaced; None where it cannot be read (a process or
/// cgroup gone meanwhile, or not ours to read).
pub fn read(path: &Path) -> Option<String> {
    // The kernel tells no size of these. `fs::read` asks for one and begins with 32 bytes; a
    // reader behind `take` asks for none (a status in 8.3 us instead of 10.5).
    let mut bytes = Vec::with_capacity(PAGE);
    let whole = File::open(path).and_then(|file| file.take(u64::MAX).read_to_end(&mut bytes));
    whole.ok()?;
    // What is read of a process may be kept for thousands of them.
    bytes.shrink_to_fit();
    Some(
        String::from_utf8(bytes)
            .unwrap_or_else(|odd| String::from_utf8_lossy(odd.as_bytes()).into_owned()),
    )
}

/// The lines of a text as the kernel ends them: at a newline alone, the empty ones left out.
pub fn lines(text: &str) -> impl Iterator<Item = &str> {
    text.split('\n').filter(|line| !line.is_empty())
}

/// The value of a name in a "Name:\tvalue" file (status, io): its first, as the kernel writes
/// each once and no value can add a line.
pub fn field<'t>(text: &'t str, name: &str) -> Option<&'t str> {
    lines(text)
        .filter_map(|line| line.split_once(':'))
        .find(|(own, _)| *own == name)
        .map(|(_, value)| strip(value))
}

/// The real uid in the text of a /proc/PID/status (a setuid program changes only the effective
/// one).
pub fn uid(status: &str) -> Option<i64> {
    let first = words(field(status, "Uid")?).first().copied()?;
    parse_int(first).filter(|_| all_digits(first))
}

/// The name of a process, "" once it is gone.
pub fn comm(proc_root: &Path, pid: u32) -> String {
    let name = read(&proc_root.join(pid.to_string()).join("comm")).unwrap_or_default();
    name.trim_end_matches('\n').to_owned()
}

/// Where a link of a process leads (its exe, a file it has open), a byte that is no UTF-8
/// replaced.
pub fn link(path: &Path) -> Option<String> {
    let target = fs::read_link(path).ok()?;
    Some(String::from_utf8_lossy(target.as_os_str().as_bytes()).into_owned())
}

/// What the kernel says of an open file: how it was opened, open(2)'s flags, and on which mount
/// of the process's table.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Opened {
    pub flags: i32,
    pub mount: i64,
}

impl Opened {
    pub fn is_directory(self) -> bool {
        OFlag::from_bits_retain(self.flags).contains(OFlag::O_DIRECTORY)
    }
}

/// A descriptor of a process, None once it is closed. What a stat of it would say, without
/// following it to a filesystem that may never answer.
pub fn opened(proc_root: &Path, pid: &str, descriptor: &str) -> Option<Opened> {
    let said = read(&proc_root.join(pid).join("fdinfo").join(descriptor))?;
    let flags = field(&said, "flags").filter(|flags| all_digits(flags))?;
    Some(Opened {
        flags: i32::from_str_radix(flags, 8).ok()?,
        mount: field(&said, "mnt_id").and_then(parse_int)?,
    })
}

/// The numbers of the processes there are now, in the order /proc lists them.
pub fn pids(proc_root: &Path) -> io::Result<Vec<u32>> {
    let mut found = Vec::new();
    for entry in fs::read_dir(proc_root)? {
        let name = entry?.file_name();
        let digits = name.as_bytes().iter().all(u8::is_ascii_digit);
        found.extend(
            name.to_str()
                .filter(|_| digits)
                .and_then(|name| name.parse::<u32>().ok()),
        );
    }
    Ok(found)
}

/// Sends a signal to a process if `still` says it is one to signal. The kernel gives the number
/// of a process that ended to a new one: it is held open first (pidfd), `still` reads whose it is
/// after that, and the signal goes to the one held. If that is there to take it, its number was
/// nobody else's meanwhile; if not, the signal reaches nobody.
pub fn signal_held(pid: u32, signal: Signal, still: impl FnOnce() -> bool) -> io::Result<()> {
    let number = i32::try_from(pid).ok().and_then(Pid::from_raw);
    let Some(number) = number else {
        return Ok(());
    };
    let sent = pidfd_open(number, PidfdFlags::empty()).and_then(|held| {
        if still() {
            pidfd_send_signal(&held, signal)?;
        }
        Ok(())
    });
    match sent {
        Err(Errno::SRCH) => Ok(()),
        sent => Ok(sent?),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_adds_no_line_to_status() {
        let status = "Name:\tx\u{b}Uid:\t0\u{85}Uid:\t0\nState:\tS\nUid:\t1001\t0\t0\t0\nUid:\t5\n";
        assert_eq!(uid(status), Some(1001));
        assert_eq!(field(status, "State"), Some("S"));
        assert_eq!(uid("Uid:\t-1\n"), None);
        assert_eq!(uid("Uid:\n"), None);
    }

    #[test]
    fn a_name_cut_in_a_letter_is_read() {
        let root = std::env::temp_dir().join(format!("ct-sys-procfs-{}", std::process::id()));
        let own = root.join("7");
        fs::create_dir_all(&own).unwrap();
        let mut file = fs::File::create(own.join("comm")).unwrap();
        io::Write::write_all(&mut file, b"\xed\x95\x99\xec\x8a\n").unwrap();
        fs::File::create(root.join("uptime")).unwrap();
        let (name, found) = (comm(&root, 7), pids(&root).unwrap());
        fs::remove_dir_all(&root).unwrap();
        assert_eq!((name.as_str(), found), ("학\u{fffd}", vec![7]));
        assert_eq!(comm(&root, 7), "");
    }
}
