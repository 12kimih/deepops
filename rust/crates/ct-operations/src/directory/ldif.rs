//! What a restore test looks for in LDIF text. It is bytes: a value may be of any script.

fn lines(ldif: &[u8]) -> impl Iterator<Item = &[u8]> {
    ldif.split(|&byte| byte == b'\n')
}

/// The number of entries: the lines that begin with `dn:`, those in base64 (`dn::`) too.
pub(super) fn entries(ldif: &[u8]) -> usize {
    lines(ldif)
        .filter(|line| line.starts_with(b"dn: ") || line.starts_with(b"dn:: "))
        .count()
}

/// Whether there is an entry of a person below ou=people of the suffix.
pub(super) fn has_people(ldif: &[u8], suffix: &str) -> bool {
    let branch = format!(",ou=people,{suffix}");
    lines(ldif).any(|line| {
        line.strip_prefix(b"dn: uid=")
            .and_then(|rest| rest.strip_suffix(branch.as_bytes()))
            .is_some_and(|login| !login.is_empty() && !login.contains(&b','))
    })
}

/// Whether a line is this one, letters of either case alike.
pub(super) fn has_line(ldif: &[u8], line: &str) -> bool {
    lines(ldif).any(|own| own.eq_ignore_ascii_case(line.as_bytes()))
}
