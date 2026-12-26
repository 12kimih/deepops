//! Who is at a login now, by logind.

use std::collections::BTreeSet;
use std::time::Duration;

use ct_sys::output;
use ct_sys::proc::Failed;
use ct_text::number::parse_int;
use ct_text::text::{all_digits, words};

use super::RULE;
use crate::ask;
use crate::host::property;

const TIMEOUT: Duration = Duration::from_secs(15);

/// The people at a login: logind's sessions in state active or online that are remote (SSH) or
/// on a terminal; a cron job's is nobody's. None where logind does not answer, which is said:
/// then nobody counts as gone.
pub(super) fn present(loginctl: &str) -> Option<BTreeSet<i64>> {
    match shown(loginctl) {
        Ok(text) => Some(text.split("\n\n").filter_map(person).collect()),
        Err(error) => {
            output::say(&format!("host-evidence: {RULE}: logind: {error}"));
            None
        }
    }
}

fn shown(loginctl: &str) -> Result<String, Failed> {
    let listed = ask::answer(
        &[loginctl, "list-sessions", "--no-legend", "--no-pager"],
        TIMEOUT,
    )?;
    let ids: Vec<&str> = listed
        .split('\n')
        .filter_map(|line| words(line).first().copied())
        .collect();
    if ids.is_empty() {
        return Ok(String::new());
    }
    let mut argv = vec![loginctl, "show-session", "--no-pager"];
    // One -p a property: systemd 252 prints nothing for a comma-separated list.
    for name in ["Id", "User", "State", "Remote", "TTY", "Type"] {
        argv.extend(["-p", name]);
    }
    argv.extend(ids);
    ask::answer(&argv, TIMEOUT)
}

/// The person of a session's block who is there.
fn person(block: &str) -> Option<i64> {
    let of = |name| property(block, name).unwrap_or_default();
    let here = of("Remote") == "yes"
        || !of("TTY").is_empty()
        || matches!(of("Type"), "tty" | "x11" | "wayland" | "mir");
    let user = of("User");
    let there = here && matches!(of("State"), "active" | "online") && all_digits(user);
    there.then(|| parse_int(user)).flatten()
}
