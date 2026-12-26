//! A login name: the one rule, for whatever takes one. It takes every name the supported
//! platforms' useradd creates and refuses only what breaks something, saying what
//! (docs/deepops/accounts.md, "Login names").

use ct_text::Json;

/// What utmp records of a name, and what useradd takes on the RHEL family.
const MAX_LENGTH: usize = 32;

/// Why a value cannot be a login; None when it can.
pub fn value_problem(value: &Json) -> Option<String> {
    let kind = match value {
        Json::Str(name) => return problem(name).map(str::to_owned),
        Json::Null => "nothing",
        Json::Bool(_) => "true or false",
        Json::Int(_) | Json::Big(_) | Json::Float(_) => "a number",
        Json::List(_) => "a list",
        Json::Map(_) => "a dict",
    };
    Some(format!(
        "YAML read it as {kind} ({}), not a name: write the login in quotes",
        value.repr()
    ))
}

/// Why a name cannot be a login; None when it can.
pub fn problem(name: &str) -> Option<&'static str> {
    let portable = |c: char| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-');
    if name.is_empty() {
        Some("empty")
    } else if name.len() > MAX_LENGTH {
        Some("longer than 32 characters (utmp records no more, useradd refuses it)")
    } else if !name.chars().all(portable) {
        Some(
            "only letters, digits, '.', '_' and '-' (POSIX's portable user name; useradd refuses others)",
        )
    } else if name.starts_with('-') {
        Some("starts with '-' (POSIX; every command would read it as an option)")
    } else if name.starts_with('.') {
        Some("starts with '.' (its home would be hidden, and tools take a dot file for their own)")
    } else if name.chars().all(|c| c.is_ascii_digit()) {
        Some("all digits (it would be read as a UID; useradd refuses it)")
    } else if is_number(name) {
        Some(
            "a number (1_000, 0x1f): Ansible's modules and setquota would take it for a UID or GID",
        )
    } else {
        None
    }
}

/// Whether a program reads the name as a number before it looks the name up: Python's `int()`
/// (Ansible's modules), or C's `strtoul` with base 0 (setquota).
fn is_number(name: &str) -> bool {
    let digits =
        |text: &str, radix: u32| !text.is_empty() && text.chars().all(|c| c.is_digit(radix));
    let after = |lower: &str, upper: &str| {
        name.strip_prefix(lower)
            .or_else(|| name.strip_prefix(upper))
    };
    after("0x", "0X").is_some_and(|rest| digits(rest, 16))
        || after("0b", "0B").is_some_and(|rest| digits(rest, 2))
        || name.split('_').all(|part| digits(part, 10))
}

pub fn valid(name: &str) -> bool {
    problem(name).is_none()
}
