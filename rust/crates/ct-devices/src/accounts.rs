//! The logins of user ids, each looked up once.

use std::collections::{HashMap, HashSet};

use ct_sys::accounts::by_uid;
use ct_text::number::parse_int;
use ct_text::text::all_digits;

/// The logins found so far.
#[derive(Debug, Default)]
pub(crate) struct Logins {
    found: HashMap<i64, String>,
    /// The ids found to have none in this look. An id without an account (a container's, one a
    /// client of this host made up) stands on many rows, and each question goes to the directory.
    nameless: HashSet<i64>,
}

impl Logins {
    /// Begins another look. An id that had no login is asked for again: a directory not up yet
    /// at boot would leave every person of it a bare number.
    pub(crate) fn look_again(&mut self) {
        self.nameless.clear();
    }

    /// The login of a user id, or the id itself while none is found.
    pub(crate) fn of(&mut self, uid: i64) -> String {
        if let Some(name) = self.found.get(&uid) {
            return name.clone();
        }
        if self.nameless.contains(&uid) {
            return uid.to_string();
        }
        if let Some(user) = u32::try_from(uid).ok().and_then(by_uid) {
            self.found.insert(uid, user.name.clone());
            user.name
        } else {
            self.nameless.insert(uid);
            uid.to_string()
        }
    }
}

/// The uid of a login's slice, "user-1000.slice".
pub(crate) fn slice_uid(name: &str) -> Option<i64> {
    let uid = name.strip_prefix("user-")?.strip_suffix(".slice")?;
    parse_int(uid).filter(|_| all_digits(uid))
}
