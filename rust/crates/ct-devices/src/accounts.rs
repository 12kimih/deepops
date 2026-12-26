//! The logins of user ids, each looked up once.

use std::collections::HashMap;

use ct_sys::accounts::by_uid;
use ct_text::number::parse_int;
use ct_text::text::all_digits;

/// The logins found so far. One that has none now is asked again at the next look: a directory
/// not up yet at boot would leave every person of it a bare number.
#[derive(Debug, Default)]
pub(crate) struct Logins(HashMap<i64, String>);

impl Logins {
    /// The login of a user id, or the id itself while none is found.
    pub(crate) fn of(&mut self, uid: i64) -> String {
        if let Some(name) = self.0.get(&uid) {
            return name.clone();
        }
        match u32::try_from(uid).ok().and_then(by_uid) {
            Some(user) => {
                self.0.insert(uid, user.name.clone());
                user.name
            }
            None => uid.to_string(),
        }
    }
}

/// The uid of a login's slice, "user-1000.slice".
pub(crate) fn slice_uid(name: &str) -> Option<i64> {
    let uid = name.strip_prefix("user-")?.strip_suffix(".slice")?;
    parse_int(uid).filter(|_| all_digits(uid))
}
