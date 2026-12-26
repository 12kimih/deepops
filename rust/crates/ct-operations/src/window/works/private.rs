//! Each login's own /tmp and /var/tmp from now on: the settings `pam_namespace` reads are written,
//! and each person's own entries of the shared directories move into their instance, so every path
//! they use stays.
//!
//! The order leaves no session looking at the shared directories while its entries move out of
//! them, and nothing to undo by hand. The settings are written first: every session opened from
//! here on is private. A new session of each sample login is seen to get its own instance. Every
//! session still open is ended. Then the entries move. Whatever goes wrong before every entry was
//! gone through takes the settings back.

use std::collections::BTreeMap;
use std::os::unix::fs::MetadataExt as _;
use std::path::{Path, PathBuf};

use ct_site::config::Kind;
use ct_site::people::People;
use ct_storage::private_dirs::{self, Moved, PARENT};
use ct_sys::exits::{Failure, reason};
use ct_text::Json;
use ct_text::json::Map;
use ct_text::text::strip;

use crate::ended;
use crate::window::config::check_settings;
use crate::window::host;
use crate::window::run::{Leave, Run};
use crate::window::stop::Stop;

pub(super) const KIND: &str = "private_dirs";
/// The key of its settings file.
pub(crate) const FILE: &str = "conf_file";

/// The settings `pam_namespace` reads.
pub(crate) struct Settings {
    pub(crate) file: String,
    pub(crate) text: String,
}

pub(crate) struct Private {
    pub(super) settings: Settings,
    pub(super) paths: Vec<String>,
    /// The logins that keep the shared directories, and their sessions.
    pub(super) excluded: Vec<String>,
    /// Directories of one entry a person in the shared ones.
    pub(super) nested: Vec<String>,
    /// The session stack a login passes.
    stack: PathBuf,
}

/// How far the switch came.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Switch {
    /// The settings are not ours to take back.
    Untouched,
    On,
    /// With every entry gone through.
    Through,
}

impl Private {
    pub(super) fn read(work: &Map) -> Result<Self, String> {
        let needed = [
            (FILE, Kind::Text),
            ("conf_text", Kind::Text),
            ("paths", Kind::List),
            ("excluded", Kind::List),
        ];
        let optional = [("nested", Kind::List), ("session_stack", Kind::Text)];
        check_settings(work, &needed, &optional)?;
        let text = |key: &str| work.get(key).map(Json::text).unwrap_or_default();
        let list = |key: &str| -> Vec<String> {
            let items = work.get(key).map_or(&[][..], Json::items);
            items.iter().map(ended::shown).collect()
        };
        if !text(FILE).starts_with('/') || strip(text("conf_text")).is_empty() {
            return Err("conf_file is an absolute path and conf_text its content".to_owned());
        }
        let (paths, nested) = (list("paths"), list("nested"));
        if paths.is_empty() || !paths.iter().all(|path| path.starts_with('/')) {
            return Err("paths are absolute directories".to_owned());
        }
        private_dirs::check_nested(&paths, &nested).map_err(|why| format!("nested: {why}"))?;
        let stack = work.get("session_stack").map(Json::text);
        Ok(Private {
            settings: Settings {
                file: text(FILE).to_owned(),
                text: text("conf_text").to_owned(),
            },
            paths,
            excluded: list("excluded"),
            nested,
            stack: PathBuf::from(stack.unwrap_or(private_dirs::SESSION_STACK)),
        })
    }

    fn file(&self) -> &Path {
        Path::new(&self.settings.file)
    }

    pub(super) fn is_done(&self) -> bool {
        private_dirs::active(self.file())
    }

    pub(super) fn refusals(&self) -> Vec<String> {
        let parents = self
            .paths
            .iter()
            .map(|path| private_dirs::instance_parent(path));
        let missing = parents.filter(|parent| !Path::new(parent).is_dir());
        let mut out: Vec<String> = missing
            .map(|parent| format!("{parent} is missing (roles/login_private_dirs makes it)"))
            .collect();
        if !private_dirs::in_login_stack(&self.stack) {
            out.push(format!(
                "pam_namespace is not in {} (roles/login_private_dirs turns it on at a deploy)",
                self.stack.display()
            ));
        }
        out
    }

    /// Writes the settings; whether anything changed.
    fn activate(&self, _: &Leave) -> Result<bool, Failure> {
        private_dirs::activate(self.file(), &self.settings.text)
    }

    fn migrate(&self, people: &People, _: &Leave) -> Result<Moved, Failure> {
        let (excluded, nested) = (&self.excluded, &self.nested);
        private_dirs::migrate(&self.paths, excluded, nested, people, PARENT)
    }

    /// The logins a switch is proved with.
    fn proving<'a>(&'a self, run: &'a Run<'_>) -> impl Iterator<Item = &'a String> {
        let logins = run.config.login_users.iter();
        logins.filter(|login| !self.excluded.contains(login))
    }

    /// Whose new session does not see their own instance: the proof, without logging in over the
    /// network as anyone, that `pam_namespace` does what the settings say.
    fn unproven(&self, run: &Run<'_>) -> Vec<String> {
        let mut out = Vec::new();
        for login in self.proving(run) {
            for path in &self.paths {
                // The session makes the instance, where there was none.
                let seen = host::inode_as(login, path);
                let own = private_dirs::instance(path, login).metadata().ok();
                let own = own.filter(std::fs::Metadata::is_dir);
                if seen.is_none() || seen != own.map(|own| own.ino()) {
                    out.push(format!(
                        "a new session of {login} does not get its own {path}"
                    ));
                }
            }
        }
        out
    }

    pub(super) fn carry(&self, run: &mut Run<'_>, label: &str) -> Result<(), Stop> {
        let leave = run.take("switch the private directories on", None)?;
        let refused = self.refusals();
        if !refused.is_empty() {
            return Err(Stop::Skip(refused.join("; ")));
        }
        // Without a login to prove it with, nobody's session ends and nothing moves: a switch
        // that did not take would leave every person's entries out of their sight.
        if self.proving(run).next().is_none() {
            return Err(Stop::Skip(
                "no login to prove it with (the window's login_users, none of them excluded)"
                    .to_owned(),
            ));
        }
        let mut switch = Switch::Untouched;
        let done = self.switch(run, label, &leave, &mut switch);
        if switch == Switch::On {
            self.take_back(run, label)?;
        }
        match done {
            // What the window may not take, or a file refuses, leaves the work undone.
            Err(Stop::Refused(why)) => Err(Stop::Skip(why)),
            Err(Stop::Failed(why)) if !Stop::is_last(&why) => Err(Stop::Skip(ended::words(&why))),
            done => done,
        }
    }

    /// The settings gone, said when they could not be: never in place of what cut the work short,
    /// which is what the administrators need first.
    fn take_back(&self, run: &mut Run<'_>, label: &str) -> Result<(), Failure> {
        let Err(Failure::File { error, .. }) = private_dirs::deactivate(self.file()) else {
            return Ok(());
        };
        run.note(&format!(
            "{label}: {} could not be removed ({}): each login opens on its own directories, whose \
             entries did not all move; remove it by hand",
            self.settings.file,
            reason(&error)
        ))
    }

    /// A run that was killed, or cut off by a reboot, took nothing back itself: with its mark still
    /// there and the settings on, every login opened on an instance its entries had not reached.
    pub(super) fn finish(&self, run: &mut Run<'_>, label: &str) -> Result<(), Failure> {
        if !run.has_begun(label) || !self.is_done() {
            return Ok(());
        }
        run.note(&format!(
            "{label}: cut short before every entry had moved: the settings taken back"
        ))?;
        self.take_back(run, label)
    }

    fn switch(
        &self,
        run: &mut Run<'_>,
        label: &str,
        leave: &Leave,
        switch: &mut Switch,
    ) -> Result<(), Stop> {
        private_dirs::check_parents(&self.paths, PARENT)?;
        run.began(label)?;
        let wrote = self.activate(leave)?;
        *switch = Switch::On;
        let wrong = self.unproven(run);
        if !wrong.is_empty() {
            if wrote {
                run.ended(label)?;
            }
            return Err(Stop::Skip(wrong.join("; ")));
        }
        // A session left open keeps the shared view while its entries would move out of it.
        if !run.end_sessions(&self.excluded)? {
            return Err(Stop::Skip(
                "not every login session ended (the notes say whose): nothing moved, the settings \
                 taken back"
                    .to_owned(),
            ));
        }
        let leave = run.take("move people's entries into their own directories", None)?;
        let people = host::people().map_err(Failure::from)?;
        let moved = self.migrate(&people, &leave)?;
        let count = moved.moved.len();
        run.log(&format!(
            "{label}: {count} entries moved into their owners' instances"
        ))?;
        run.ended(label)?;
        *switch = Switch::Through;
        for path in &moved.blocked {
            run.note(&format!(
                "{label}: {} stays in the shared directory (the instance has the name)",
                path.display()
            ))?;
        }
        for (path, why) in &moved.failed {
            let path = path.display();
            run.note(&format!(
                "{label}: {path} stays in the shared directory ({why})"
            ))?;
        }
        // What runs outside a session is not ended and keeps the shared directories: its owner's
        // entries moved away from under it, so an administrator hears whose.
        let stray = if run.config.rehearsal {
            BTreeMap::new()
        } else {
            host::outside_sessions(&people, &self.excluded)?
        };
        if !stray.is_empty() {
            let whose: Vec<String> = stray
                .iter()
                .map(|(login, n)| format!("{login} {n}"))
                .collect();
            run.note(&format!(
                "{label}: processes outside a login session (a cron job, a per-user server) still \
                 see the shared directories, without the entries moved: {}",
                whose.join(", ")
            ))?;
        }
        Ok(())
    }
}
