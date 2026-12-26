//! Accounts and groups, asked of the host's own name service (files, SSSD), as `getent` asks.

use nix::unistd::{Gid, Group, Uid, User, geteuid, getgroups, getuid};

/// The entry of an account's name; None where there is none or the directory does not answer.
pub fn by_name(name: &str) -> Option<User> {
    User::from_name(name).ok().flatten()
}

/// The entry of an account's number.
pub fn by_uid(uid: u32) -> Option<User> {
    User::from_uid(Uid::from_raw(uid)).ok().flatten()
}

pub fn is_root() -> bool {
    geteuid().is_root()
}

/// The names of the groups this process is in; one without a name is left out.
pub fn own_groups() -> Vec<String> {
    let named = |gid: Gid| Group::from_gid(gid).ok().flatten().map(|group| group.name);
    getgroups()
        .unwrap_or_default()
        .into_iter()
        .filter_map(named)
        .collect()
}

/// Who runs the command: $USER, as the login set it, else the account of the uid; the uid
/// itself when even that cannot be looked up (the directory service is down).
pub fn me() -> String {
    if let Some(user) = std::env::var("USER").ok().filter(|user| !user.is_empty()) {
        return user;
    }
    let uid = getuid().as_raw();
    by_uid(uid).map_or_else(|| uid.to_string(), |user| user.name)
}
