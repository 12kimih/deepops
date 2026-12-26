//! What this process, and what it starts, may do.

use nix::sys::resource::{Resource, getrlimit, setrlimit};

/// No core of this process or of what it starts is ever stored: a program of ours that crashes
/// holds what it read, a token or a password, and a core lies on the disk for weeks. A unit's or a
/// shell's limit may allow one; the hard limit stays, for what a person starts from here.
/// `systemd-coredump` keeps to it and still logs the crash.
pub fn no_core() {
    // Neither can fail: every process may read its limits and lower the soft one.
    if let Ok((_, hard)) = getrlimit(Resource::RLIMIT_CORE) {
        let lowered = setrlimit(Resource::RLIMIT_CORE, 0, hard);
        debug_assert!(lowered.is_ok(), "{lowered:?}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_core_is_not_stored_and_the_hard_limit_stays() {
        let (_, hard) = getrlimit(Resource::RLIMIT_CORE).unwrap();
        no_core();
        assert_eq!(getrlimit(Resource::RLIMIT_CORE).unwrap(), (0, hard));
    }
}
