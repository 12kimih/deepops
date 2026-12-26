//! What a window says in Slack: a line in the status channel, a call to the administrators, and a
//! message to each person whose jobs it takes. A window never fails for it.

use std::collections::HashSet;
use std::fs;

use ct_notify::cards::{self, Said, Severity};
use ct_notify::notices::{Memory, due};
use ct_notify::rich;
use ct_notify::slack::{Class, DailyLog, Dm, Error, Post, Setup, Slack, mentioning};
use ct_site::enforcement::REPORT_ONLY;
use ct_sys::digest::{Algorithm, hex};
use ct_sys::exits::{Failure, reason};
use ct_text::i18n::{self, Language};
use ct_text::text::{strip, words};
use ct_text::{Json, number};
use indexmap::IndexMap;

use super::config::Config;
use super::jobs::{Job, affected, in_order};
use super::moment::Moment;
use super::run::Run;
use super::state::Key;
use super::stop::Stop;
use super::text;

/// Seconds before a confirmed window's start at which the status channel hears of it again.
const REMINDED: [i64; 2] = [24 * 3600, 3600];
/// Seconds between two looks for jobs whose owners are told: the two times people are told at are
/// days apart.
const LOOKED: f64 = 1800.0;

/// A message for a person: what it is about, and how it is headed.
struct About {
    kind: &'static str,
    title: &'static str,
}

const CANCEL: About = About {
    kind: "maintenance-cancel",
    title: "점검에 따른 잡 취소 예정",
};
const CANCELLED: About = About {
    kind: "maintenance-cancelled",
    title: "점검에 따른 잡 취소",
};
const MOVE: About = About {
    kind: "maintenance-move",
    title: "점검에 따른 경로 변경",
};

/// The administrators' group as a message mentions it, or "" where the site has none.
fn admin_mention(config: &Config) -> String {
    let group = &config.admin_group;
    if group.is_empty() {
        String::new()
    } else {
        format!("<!subteam^{group}>")
    }
}

/// The client; None without a token, and for a rehearsal. An error says why the token was not read.
pub(super) fn client(config: &Config) -> Result<Option<Slack>, String> {
    if config.token_file.is_empty() || config.rehearsal {
        return Ok(None);
    }
    let token = fs::read(&config.token_file)
        .map_err(|error| format!("{}: {}", config.token_file, reason(&error)))?;
    let token = String::from_utf8_lossy(&token);
    let token = strip(&token);
    if token.is_empty() {
        return Ok(None);
    }
    let mut places = vec![(config.admin_channel.clone(), "admin".to_owned())];
    places.push((config.channel.clone(), "status".to_owned()));
    let log = Some(&config.dm_log_channel).filter(|channel| !channel.is_empty());
    let setup = Setup {
        tells: config.medium.tells(),
        places,
        log: log.map(|channel| DailyLog::of_notices(channel)),
        admins: admin_mention(config),
        ..Setup::default()
    };
    Ok(Some(Slack::new(token, setup)))
}

impl Run<'_> {
    /// An error of Slack's, said in the journal; what ends the program is passed on.
    fn heard(&self, whom: &str, error: Error) -> Result<(), Failure> {
        match error {
            Error::Host(failure) if Stop::is_last(&failure) => Err(failure),
            error => self.log(&format!("slack: {whom}{error}")),
        }
    }

    /// A text as people read it: on report, with the words that say nothing is taken yet.
    fn worded(&self, text: &str, language: Language) -> String {
        if self.config.acts() {
            text.to_owned()
        } else {
            format!("{text}\n{}", i18n::say(language, REPORT_ONLY))
        }
    }

    /// One line in the status channel, as the notice promised.
    pub(super) fn say(&mut self, text: &str) -> Result<(), Failure> {
        let text = self.worded(text, cards::language_of("status"));
        self.log(&format!("says: {text}"))?;
        let post = Post {
            channel: &self.config.channel,
            text: &text,
            class: Some(Class::Event),
            ..Post::default()
        };
        self.post(&post)
    }

    /// Whether anybody can be told anything; why not is said, once, where the token is to blame.
    fn can_tell(&mut self) -> Result<bool, Failure> {
        if let Some(why) = self.mute.take() {
            self.log(&format!("slack: {why}: nobody is told anything"))?;
        }
        Ok(self.slack.is_some())
    }

    fn post(&mut self, post: &Post<'_>) -> Result<(), Failure> {
        self.can_tell()?;
        let slack = self.slack.as_mut().filter(|_| !post.channel.is_empty());
        match slack.map(|slack| slack.post(post)) {
            Some(Err(error)) => self.heard("", error),
            _ => Ok(()),
        }
    }

    /// What the administrators must know or do, in the form of an alert, mentioning their group,
    /// each thing once. When the window is planned for is said here, for all of them.
    pub(super) fn call(
        &mut self,
        severity: Severity,
        what: &str,
        said: &Said<'_>,
    ) -> Result<(), Failure> {
        let planned = if self.start == Moment(0.0) {
            String::new()
        } else {
            format!("Planned for {}", self.start.plain())
        };
        let said = Said {
            when: &planned,
            ..*said
        };
        let (text, blocks) = cards::call(severity, what, &said);
        let read = words(&rich::read(&blocks)).join(" ");
        self.log(&format!("calls the administrators: {read}"))?;
        let (text, blocks) = mentioning(&admin_mention(self.config), &text, &blocks);
        let digest = hex(Algorithm::Sha256, read.as_bytes());
        let key = format!("maintenance:{}", digest.get(..16).unwrap_or(&digest));
        self.post(&Post {
            channel: &self.config.admin_channel,
            text: &text,
            blocks: &blocks,
            class: Some(Class::Action(&key)),
            ..Post::default()
        })
    }

    /// Whether a person's notice is made at all: someone is told, or the administrators keep a
    /// record of it.
    fn makes_notices(&mut self) -> Result<bool, Failure> {
        let records = !self.config.dm_log_channel.is_empty();
        Ok(self.config.medium.makes(records) && self.can_tell()?)
    }

    /// The Slack members looked up so far have their place in the state, whether one is or not.
    fn know_members(&mut self) {
        self.state.change(Key::Members, |_| ());
    }

    /// Tells a person, and records under the key that they were, only once Slack confirmed it: the
    /// next look tries again.
    fn tell(&mut self, login: &str, about: &About, text: &str, key: &str) -> Result<(), Failure> {
        let Some(slack) = &mut self.slack else {
            return Ok(());
        };
        let mut blocks = Vec::new();
        blocks.extend(cards::title(about.title, "").ok());
        blocks.extend(rich::blocks(text));
        let config = self.config;
        let sent = self.state.change(Key::Members, |known| {
            let member = slack.member(login, &config.members, &config.email_domain, known)?;
            slack.dm(&Dm {
                member: &member,
                login,
                kind: about.kind,
                text,
                blocks: &blocks,
                ..Dm::default()
            })
        });
        match sent {
            Ok(_) => {
                let now = Moment::now().0;
                self.state
                    .change(Key::Told, |told| told.insert(key, now.into()));
                Ok(())
            }
            Err(error) => self.heard(&format!("{login}: "), error),
        }
    }

    /// After the start's cancel: each person whose jobs it cancelled, one message of them, once a
    /// window.
    pub(super) fn tell_cancelled(
        &mut self,
        owners: &IndexMap<&str, Vec<&Job>>,
    ) -> Result<(), Failure> {
        if owners.is_empty() || !self.makes_notices()? {
            return Ok(());
        }
        self.know_members();
        let mut owners: Vec<_> = owners.iter().collect();
        owners.sort_unstable_by_key(|&(login, _)| login);
        for (login, jobs) in owners {
            let key = format!("{}|cancelled|{login}", self.config.start);
            if self.state.get(Key::Told).find(&key).is_none() {
                let text = text::cancelled(self.start, &in_order(jobs.iter().copied()));
                self.tell(login, &CANCELLED, &text, &key)?;
            }
        }
        self.save()
    }

    /// A line a day and an hour before the start, each once: people plan by it, so only of a
    /// window that will run. One stated or confirmed late gets the one line that still fits.
    pub(super) fn remind(&mut self) -> Result<(), Failure> {
        let left = self.start.0 - Moment::now().0;
        let reminded = self.state.get(Key::Reminded).items().to_vec();
        let due = REMINDED.into_iter().map(Json::from);
        let due: Vec<Json> = due
            .filter(|before| before.as_float().is_some_and(|before| left <= before))
            .filter(|before| !reminded.contains(before))
            .collect();
        if due.is_empty() || !self.config.acts() || !self.is_confirmed() {
            return Ok(());
        }
        self.say(&text::ahead(&self.config.title, self.start, self.end()))?;
        for before in due {
            self.state.push(Key::Reminded, before);
        }
        self.save()
    }

    /// Before the start: each person whose job the window cancels, and what each work has to tell,
    /// once when the window is first seen and once a day before. Only a notice: the start cancels
    /// what it cancels whether or not anyone was told. On report nothing will be taken, so nobody
    /// is told.
    pub(super) fn notify(&mut self) -> Result<(), Failure> {
        let now = Moment::now();
        if !self.config.acts() || !self.makes_notices()? || now >= self.start {
            return Ok(());
        }
        let looked = self.state.get(Key::Looked).as_float().unwrap_or(0.0);
        if now.0 - looked < LOOKED {
            return Ok(());
        }
        let Some(jobs) = self.jobs()? else {
            return Ok(());
        };
        // Slurm may have taken its time: from here on the clock is asked again.
        self.state.set(Key::Looked, Moment::now().0);
        self.know_members();
        let mut made: Vec<(String, &About, String)> = Vec::new();
        let mut add = |login: &str, about: &'static About, text: String| {
            made.push((login.to_owned(), about, text));
        };
        // What a work tells of its own jobs says their cancel too: one fact, told once.
        let mut spoken: HashSet<String> = HashSet::new();
        for work in &self.config.works {
            for told in work.tells(self, &jobs) {
                add(&told.user, &MOVE, told.text);
                spoken.extend(told.jobs);
            }
        }
        let mut owners: Vec<_> = affected(&jobs, &self.need(), self.start)
            .into_iter()
            .collect();
        owners.sort_unstable_by_key(|&(login, _)| login);
        for (login, own) in owners {
            let left = in_order(own.into_iter().filter(|job| !spoken.contains(&job.id)));
            if !left.is_empty() {
                let text = text::notice(self.start, self.stated_end(), &left);
                add(login, &CANCEL, text);
            }
        }
        let now = Moment::now();
        let point = if now.0 >= self.start.0 - self.config.told_again {
            "day"
        } else {
            "set"
        };
        let keyed = made.into_iter().map(|message| {
            let (login, about, _) = &message;
            let (start, kind) = (&self.config.start, about.kind);
            (format!("{start}|{point}|{kind}|{login}"), message)
        });
        let messages: IndexMap<String, (String, &About, String)> = keyed.collect();
        // Each is an event with a date: told once at each point, and for good.
        let memory = Memory {
            clear: None,
            seen: false,
        };
        let keys: Vec<&str> = messages.keys().map(String::as_str).collect();
        let time = Json::from(number::truncate(now.0));
        let due = self.state.change(Key::Told, |told| {
            let due = due(&keys, told, &time, memory).into_iter();
            due.map(str::to_owned).collect::<Vec<String>>()
        });
        for key in due {
            if let Some((login, about, text)) = messages.get(&key) {
                self.tell(login, about, text, &key)?;
            }
        }
        self.save()
    }
}
