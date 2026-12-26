//! PAM stacks edited around the tools that write them.
//!
//! pam-auth-update writes every /etc/pam.d/common-TYPE from the profiles it records, and keeps
//! what it wrote in /var/lib/pam. A hand edit of one, or a record that differs, is undone or
//! redone by its next run, whoever runs it. authselect does the same on the RHEL family.

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::path::Path;
use std::sync::LazyLock;
use std::time::Duration;

use ct_sys::proc::Call;
use ct_sys::procfs;
use ct_text::text::{lines, lstrip, strip, words};
use regex::Regex;

use super::matches;
use crate::fixed;

const TYPES: [&str; 5] = [
    "auth",
    "account",
    "password",
    "session",
    "session-noninteractive",
];
const PAM: &str = "/etc/pam.d";
const SAVED: &str = "/var/lib/pam";
const TIMEOUT: Duration = Duration::from_secs(60);
static CONTROL: LazyLock<Regex> = LazyLock::new(|| fixed(r"^(\[[^\]]*\]|\S+)\s+"));
static ADOPTS: LazyLock<Regex> = LazyLock::new(|| fixed(r"(?m)^[^#\n]*pam_slurm_adopt\.so"));
static LOGIND: LazyLock<Regex> = LazyLock::new(|| fixed(r"(?m)^[^#\n]*pam_systemd\.so"));

/// A line's module and arguments, white space collapsed. The control field is left out: it
/// differs between the saved state and the file, where pam-auth-update turns "end" into jumps.
fn module_line(line: &str) -> String {
    words(&CONTROL.replace(strip(line), "")).join(" ")
}

/// The module lines of each profile of a saved state.
fn saved(text: &str) -> BTreeMap<String, Vec<String>> {
    let mut saved: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut current = String::new();
    for line in lines(text) {
        if let Some(name) = line.strip_prefix("Module: ") {
            strip(name).clone_into(&mut current);
            saved.entry(current.clone()).or_default();
        } else if !strip(line).is_empty() && !current.is_empty() {
            saved
                .entry(current.clone())
                .or_default()
                .push(module_line(line));
        }
    }
    saved
}

/// The module lines of a common-* file between pam-auth-update's markers.
fn active(text: &str) -> HashSet<String> {
    let mut active = HashSet::new();
    let mut inside = false;
    for line in lines(text) {
        if line.starts_with("# here are the per-package modules") {
            inside = true;
        } else if line.starts_with("# end of pam-auth-update config") {
            inside = false;
        } else if inside && !strip(line).is_empty() && !lstrip(line).starts_with('#') {
            let line = strip(line);
            // Without its type (auth, session, ...).
            let after = line
                .find(ct_text::chars::is_space)
                .and_then(|at| line.get(at..));
            active.insert(module_line(after.unwrap_or_default()));
        }
    }
    active
}

/// The profiles pam-auth-update records in debconf (a question that was seen is marked "* ");
/// None where debconf has none.
fn recorded() -> Option<BTreeSet<String>> {
    // Without debconf there is no record to compare.
    let done = Call::new(["debconf-show", "libpam-runtime"], TIMEOUT)
        .run()
        .ok()?;
    let profiles = lines(&done.stdout).into_iter().find_map(|line| {
        let line = lstrip(strip(line).trim_start_matches('*'));
        line.strip_prefix("libpam-runtime/profiles:")
            .map(str::to_owned)
    })?;
    let profiles = profiles
        .split(',')
        .map(strip)
        .filter(|name| !name.is_empty());
    Some(profiles.map(str::to_owned).collect())
}

/// Whether sshd adopts logins into Slurm jobs.
fn adopts() -> bool {
    matches(&Path::new(PAM).join("sshd"), &ADOPTS)
}

/// What pam-auth-update's next run would change, or should not have: a saved profile's line that
/// is not active in its file, the profiles recorded that differ from those it last wrote, and
/// `pam_systemd` where sshd adopts logins into jobs (it would take them out of theirs).
pub(crate) fn drift() -> Vec<String> {
    let recorded = recorded();
    let (mut found, mut written) = (Vec::new(), BTreeSet::new());
    for kind in TYPES {
        let path = Path::new(PAM).join(format!("common-{kind}"));
        let state = procfs::read(&Path::new(SAVED).join(kind));
        let Some((state, text)) = state.zip(procfs::read(&path)) else {
            continue;
        };
        let active = active(&text);
        for (profile, lines) in saved(&state) {
            for line in lines.iter().filter(|line| !active.contains(*line)) {
                found.push(format!(
                    "{}: {profile} line not active: {line}",
                    path.display()
                ));
            }
            written.insert(profile);
        }
    }
    written.remove("null");
    if let Some(recorded) = recorded.as_ref().filter(|_| !written.is_empty()) {
        for profile in recorded.difference(&written) {
            found.push(format!(
                "pam-auth-update records {profile}, which its files lack"
            ));
        }
        for profile in written.difference(recorded) {
            found.push(format!(
                "pam-auth-update wrote {profile}, which it no longer records"
            ));
        }
    }
    if adopts() {
        let session = Path::new(PAM).join("common-session");
        if matches(&session, &LOGIND) {
            let what = "pam_systemd on where sshd adopts logins into Slurm jobs";
            found.push(format!("{}: {what}", session.display()));
        }
        if recorded.is_some_and(|recorded| recorded.contains("systemd")) {
            let what = "pam-auth-update records systemd where sshd adopts logins into Slurm jobs";
            found.push(what.to_owned());
        }
    }
    found
}

/// What authselect would rewrite, each file its check finds edited outside it; and a line of the
/// stack sshd includes that `pam_slurm_adopt` conflicts with, where it adopts logins into jobs.
pub(crate) fn authselect_drift() -> Vec<String> {
    let Ok(done) = Call::new(["authselect", "check"], TIMEOUT).run() else {
        return Vec::new();
    };
    let said = done.stdout + &done.stderr;
    let mut found: Vec<String> = lines(&said)
        .into_iter()
        .filter_map(|line| line.strip_prefix("[error] "))
        .map(|line| format!("authselect: {}", strip(line)))
        .collect();
    if !adopts() {
        return found;
    }
    let stack = Path::new(PAM).join("password-auth");
    for (kind, name) in [
        ("session", "pam_systemd.so"),
        ("account", "pam_localuser.so"),
    ] {
        let line = fixed(&format!(
            r"(?m)^\s*-?{kind}\s+\S+\s+{}",
            regex::escape(name)
        ));
        if matches(&stack, &line) {
            found.push(format!(
                "{}: {name} in {kind} where sshd adopts logins into Slurm jobs",
                stack.display()
            ));
        }
    }
    found
}
