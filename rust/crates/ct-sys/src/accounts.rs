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

/// Whether a login as looked up here, or as Slurm gives it, stands for none: a number, as both
/// write one there is no name for, or nothing. Whose it is is not known then, so no rule may act
/// on it (an exempt login is known by its name). Why there is none cannot be told on the host:
/// `nss_sss` says "no such account" too while sssd is out of reach.
pub fn is_unnamed(user: &str) -> bool {
    user.chars().all(|digit| digit.is_ascii_digit())
}

/// Whether a program is in one of these directories of a home: below a directory named as the
/// home is, by the text alone. A home that a link leads to, and an entry of it kept on another
/// disk, are under the login's name too, as homes are named; nothing is read at the home, which
/// may be on a server that does not answer.
pub fn in_home(program: &str, home: &str, directories: &[&str]) -> bool {
    let name = home.trim_end_matches('/').rsplit('/').next();
    let name = name.filter(|name| !name.is_empty());
    let is_in = |name: &str| {
        let mut places = directories
            .iter()
            .map(|directory| format!("/{name}/{directory}/"));
        places.any(|place| program.contains(&place))
    };
    name.is_some_and(is_in)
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_number_is_no_name() {
        assert!(["", "2004"].into_iter().all(is_unnamed));
        assert!(!["user1", "2004x", "4.kim"].into_iter().any(is_unnamed));
    }

    #[test]
    fn a_home_is_known_by_its_name() {
        for (path, home, own) in [
            ("/home/user1/.vscode-server/node", "/home/user1", true),
            ("/home/user1/.vscode-server/node", "/home/user1/", true),
            ("/data/user1/.vscode-server/node", "/home/user1", true),
            ("/home/user2/.vscode-server/node", "/home/user1", false),
            ("/home/xuser1/.vscode-server/node", "/home/user1", false),
            ("/home/user1/.vscode-server-old/node", "/home/user1", false),
            ("/home/user1/x/.vscode-server/node", "/home/user1", false),
            ("/.vscode-server/node", "/", false),
            ("", "/home/user1", false),
        ] {
            assert_eq!(in_home(path, home, &[".vscode-server"]), own, "{path}");
        }
    }
}
