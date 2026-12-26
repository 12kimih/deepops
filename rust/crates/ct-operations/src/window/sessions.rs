//! The end of people's login sessions, and the proof that they can log in again.

use std::collections::BTreeMap;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::{accounts, signals};

use ct_site::config::Error;

use super::host::{self, Group};
use super::moment::Moment;
use super::run::Run;
use super::stop::Stop;

/// Seconds the processes of ended sessions have to be gone.
const WAIT: f64 = 30.0;
/// And those killed after it: one stuck in the kernel stays longer.
const KILL_WAIT: f64 = 5.0;

/// Somebody with a session or a manager, by the number of their account.
type User = (u32, String);

impl Run<'_> {
    /// Ends every login session, and own systemd manager, of a person, but of the logins kept, of
    /// the system's accounts, and of whoever carries this run; whether each one ended.
    ///
    /// logind leaves alone a session it already counts as closing, which is what a detached tmux
    /// lives in, so each group of processes seen before is told to end too. They still write and
    /// remove files as they end: they are waited for, and what is left then is killed. A session
    /// opened meanwhile is another group and goes on.
    pub(super) fn end_sessions(&mut self, keep: &[String]) -> Result<bool, Stop> {
        if self.config.rehearsal {
            return Ok(true);
        }
        let Some(users) = host::logged_in() else {
            signals::check()?;
            self.note("loginctl did not list who is logged in: no login session was ended")?;
            return Ok(false);
        };
        let ending = match to_end(users, keep) {
            Ok(ending) => ending,
            // Who is a service is not known.
            Err(error) => {
                self.note(&format!("{error}: no login session was ended"))?;
                return Ok(false);
            }
        };
        let (mut ended, mut failed): (Vec<User>, Vec<String>) = (Vec::new(), Vec::new());
        let mut groups: BTreeMap<String, Vec<Group>> = BTreeMap::new();
        for (uid, login) in ending {
            let own = host::sessions(uid);
            let what = format!("end the login sessions of {login}");
            let leave = self.take(&what, Some("loginctl"))?;
            let done = host::taking(&leave, &["loginctl", "terminate-user", &uid.to_string()]);
            signals::check()?;
            if done.status != 0 {
                failed.push(login);
                continue;
            }
            let what = format!("end the processes of {login}'s login sessions");
            let leave = self.take(&what, Some("loginctl"))?;
            for group in &own {
                group.end(&leave);
            }
            groups.insert(login.clone(), own);
            ended.push((uid, login));
        }
        if !ended.is_empty() {
            let count = ended.len();
            self.step(&format!("ended the login sessions of {count} people"))?;
        }
        if !failed.is_empty() {
            let whose = failed.join(", ");
            self.note(&format!(
                "loginctl terminate-user failed for {whose}: their sessions may still run"
            ))?;
        }
        let left = self.wait_for_processes(&ended, &groups)?;
        if !left.is_empty() {
            let whose = left.join(", ");
            self.note(&format!(
                "processes of ended login sessions were still running: {whose}"
            ))?;
        }
        ended.retain(|(_, login)| !left.contains(login));
        self.clear_managers(&ended)?;
        Ok(left.is_empty() && failed.is_empty())
    }

    /// Waits for the processes of the sessions to be gone, killing what outlives the wait; whose
    /// outlived that too.
    fn wait_for_processes(
        &self,
        ended: &[User],
        groups: &BTreeMap<String, Vec<Group>>,
    ) -> Result<Vec<String>, Stop> {
        let lives = |login: &&String| {
            let own = groups.get(*login).into_iter().flatten();
            own.into_iter().any(Group::is_populated)
        };
        let (mut until, mut killed) = (Moment::now().plus(WAIT), false);
        loop {
            let left = ended.iter().map(|(_, login)| login).filter(lives);
            let left: Vec<String> = left.cloned().collect();
            if left.is_empty() || (killed && Moment::now() >= until) {
                return Ok(left);
            }
            if Moment::now() < until {
                signals::sleep(Duration::from_secs(1))?;
                continue;
            }
            let whose = left.join(", ");
            let what = format!("kill what is left of the login sessions of {whose}");
            let leave = self.take(&what, Some("loginctl"))?;
            let own = left.iter().filter_map(|login| groups.get(login)).flatten();
            for group in own {
                group.kill(&leave);
            }
            (until, killed) = (Moment::now().plus(KILL_WAIT), true);
        }
    }

    /// The systemd managers this run stopped and that took too long, cleared and said: the
    /// failure is this ending's, no person's.
    fn clear_managers(&mut self, ended: &[User]) -> Result<(), Failure> {
        let failed = ended.iter().filter(|(uid, _)| host::manager_failed(*uid));
        let failed: Vec<&User> = failed.collect();
        for (uid, _) in &failed {
            host::command(&["systemctl", "reset-failed", &format!("user@{uid}.service")]);
        }
        signals::check()?;
        if failed.is_empty() {
            return Ok(());
        }
        let whose: Vec<&str> = failed.iter().map(|(_, login)| login.as_str()).collect();
        let whose = whose.join(", ");
        self.note(&format!(
            "the systemd managers of {whose} failed to stop in time; cleared"
        ))
    }

    /// What stands between people and a login: the SSH server answers on each of its ports,
    /// wherever it takes them, and each sample person's key file is readable as them.
    pub(super) fn logins_barred(&self) -> Result<Vec<String>, Failure> {
        let mut out = Vec::new();
        for &port in &self.config.sshd_ports {
            let addresses = host::sshd_addresses(port);
            if addresses.is_empty() {
                out.push(format!(
                    "the SSH server's settings (sshd -T) name no address for port {port}"
                ));
            }
            let mute = addresses
                .iter()
                .filter(|address| !host::greets(address, port));
            out.extend(
                mute.map(|address| format!("no SSH server answers on port {port} of {address}")),
            );
        }
        for login in &self.config.login_users {
            let Some(keys) = host::keys_of(login) else {
                continue;
            };
            if keys.symlink_metadata().is_ok() && !host::is_readable_as(login, &keys) {
                out.push(format!("{login} cannot read {}", keys.display()));
            }
        }
        signals::check()?;
        Ok(out)
    }
}

/// Whose sessions an end of them all ends: nobody's of the system's accounts and the services', of
/// the logins kept, of one without a name (it may be one of those), or of whoever carries this
/// run. An error where the site facts do not say who
/// is a service.
pub(super) fn to_end(users: Vec<User>, keep: &[String]) -> Result<Vec<User>, Error> {
    let (mine, people) = (host::own_user(), host::people()?);
    let ends = |(uid, login): &User| {
        !people.is_service(i64::from(*uid))
            && !keep.contains(login)
            && !accounts::is_unnamed(login)
            && Some(*uid) != mine
    };
    Ok(users.into_iter().filter(ends).collect())
}
