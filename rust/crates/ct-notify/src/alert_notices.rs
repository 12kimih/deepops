//! alert-notices: Alertmanager's notices in the alert channel, every one kept, and what is open now
//! in one pinned message.
//!
//! Alertmanager posts an alert group's first notice as its message and edits that message into each
//! later one, a copy of which it posts in its thread. The first it posts nowhere else, so each
//! round copies every notice not edited yet into its own thread, once whatever restarted. An alert
//! is said once and never as a reminder, so what is still open scrolls away: the pinned message
//! lists it. Some groups Alertmanager never says the end of (one acknowledged, explained by
//! another, or ended while it restarted): a message that has carried no open group for [`SETTLE`]
//! is closed here.
//!
//! Delivering the alerts stays Alertmanager's own: with this down, they arrive all the same.

mod open;

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::process::ExitCode;
use std::time::Duration;

use ct_site::Site;
use ct_site::config::{self, Error as ConfigError, Keys, Kind};
use ct_sys::exits::{CANNOT_RUN, Failure, OK, UNKNOWN, reason};
use ct_sys::{output, signals, time};
use ct_text::Json;
use ct_text::chars::is_space;
use ct_text::json::Map;
use ct_text::text::strip;

use self::open::{Group, Said, closed, open_card, open_title, says_open};
use crate::alertmanager::{self, Alertmanager, Place};
use crate::rich;
use crate::slack::{Error, Keep, Message, Own, Record, Reply, Setup, Slack, seconds, unmentioning};

const USAGE: &str = "usage: alert-notices CONFIG.json [once]";
/// The footer Alertmanager's notices have, "Alertmanager: `NodeDown`": what tells its messages from
/// the bot's own, and which alert each is about, as the title says it in plain words.
const FOOTER: &str = "Alertmanager";
/// How far back a round reads, in seconds: an older notice is long edited or kept.
const WINDOW: f64 = 3600.0;
/// How often a round runs: well within the soonest Alertmanager edits a group's message.
const EVERY: Duration = Duration::from_secs(60);
/// What a copy is recorded as, with the notice's time.
const KEY: &str = "alert-first";
/// What the pinned list is kept as.
const OPEN_KEY: &str = "alerts-open";
/// How far back the messages still open are looked for at the start, and how long one carries no
/// open group before it is closed, in seconds: longer than a restarted Prometheus or Alertmanager
/// needs to say again what fires.
const LOOKBACK: f64 = 30.0 * 86400.0;
const SETTLE: f64 = 900.0;

const KEYS: Keys<'_> = Keys {
    needed: &[("channel", Kind::Text), ("token_file", Kind::Text)],
    optional: &[
        ("alertmanager_url", Kind::Text),
        ("auth_file", Kind::Text),
        ("ca_file", Kind::Text),
    ],
    retired: &[],
};

struct Config {
    /// Its ID, or its name (#...).
    channel: String,
    token: String,
    alertmanager: Place,
}

impl Config {
    fn load(path: &str) -> Result<Self, ConfigError> {
        let wrong = |what: String| ConfigError::Wrong {
            path: path.to_owned(),
            what,
        };
        let config = Json::Map(config::require(path, KEYS)?);
        let text = |key: &str| config.get(key).text().to_owned();
        let channel = text("channel");
        if strip(&channel).is_empty() {
            return Err(wrong("channel is empty".to_owned()));
        }
        let file = text("token_file");
        let token = fs::read_to_string(&file)
            .map_err(|error| wrong(format!("token_file cannot be read: {}", reason(&error))))?;
        let token = strip(&token).to_owned();
        if token.is_empty() {
            return Err(wrong(format!("token_file {file} is empty")));
        }
        Ok(Config {
            channel,
            token,
            alertmanager: Place::of(&config),
        })
    }
}

/// Why a round failed.
#[derive(Debug, thiserror::Error)]
enum RoundError {
    #[error(transparent)]
    Slack(#[from] Error),
    #[error(transparent)]
    Alertmanager(#[from] alertmanager::Error),
}

/// The alert an attachment of a notice is about, by its footer; None for any other attachment. A
/// notice from before 2026-12-26 has the footer alone and its alert's name first in its title.
fn alert_name(attachment: &Json) -> Option<&str> {
    let named = attachment.get("footer").text().strip_prefix(FOOTER)?;
    if named.is_empty() {
        let said = open_title(attachment.get("title").text());
        let name = said.and_then(|(_, said)| said.split(is_space).next());
        return Some(name.unwrap_or_default());
    }
    named.strip_prefix(": ")
}

/// Whether a message is a notice of Alertmanager's through the bot's token, or a copy of one.
fn is_alert(message: &Message, own: &Own) -> bool {
    let of_alert = |attachment: &Json| alert_name(attachment).is_some();
    message.is_own(own) && message.attachments().iter().any(of_alert)
}

/// Whether it is an alert group's message, not a reply.
fn is_notice(message: &Message, own: &Own) -> bool {
    message.is_top() && is_alert(message, own)
}

/// The attachments as they show: without what Slack assigned and any mention that leads a text, so
/// that two notices that say the same compare equal.
fn shown(message: &Message) -> Vec<Json> {
    let one = |attachment: &Json| {
        let fields = attachment.as_map().into_iter().flatten();
        let fields = fields.filter(|(key, _)| *key != "id");
        let fields = fields.map(|(key, value)| match value {
            Json::Str(text) if key == "text" => (key, unmentioning(text).1.into()),
            value => (key, value.clone()),
        });
        Json::Map(fields.collect())
    };
    message.attachments().iter().map(one).collect()
}

/// The record of a first notice: as it showed, any mention left in it as its text.
fn first_copy(message: &Message) -> Reply {
    const HEAD: &str = "First notice, as posted";
    Reply {
        text: HEAD.to_owned(),
        blocks: rich::blocks(&format!("_{HEAD}_")),
        attachments: rich::quiet_attachments(&shown(message)),
        ..Reply::default()
    }
}

/// The notices of a thread (an alert group's replies, oldest first) that only repeat the one kept
/// before them. A copy that says anything new, the bot's record of the first notice, and anything
/// not of Alertmanager's are kept.
pub fn repeats<'a>(thread: &'a [Message], own: &Own) -> Vec<&'a Message> {
    let mut out = Vec::new();
    let mut last = None;
    for reply in thread.iter().filter(|reply| is_alert(reply, own)) {
        let said = Some(shown(reply));
        if reply.recorded().is_none() && said == last {
            out.push(reply);
        } else {
            last = said;
        }
    }
    out
}

/// A message that says its alert is open.
struct Standing {
    said: Said,
    /// Since when it carries no open group.
    idle: Option<f64>,
}

/// The service between its rounds.
struct Service {
    config: Config,
    site: Site,
    slack: Slack,
    /// The notices settled, so that each is read once.
    done: BTreeSet<String>,
    /// The pinned list as it was last kept.
    listed: Option<Record>,
    /// The messages that say an alert is open, by their times; None: not read yet.
    standing: Option<BTreeMap<String, Standing>>,
}

impl Service {
    fn new(config: Config) -> Self {
        Service {
            slack: Slack::new(&config.token, Setup::default()),
            config,
            site: Site::load(),
            done: BTreeSet::new(),
            listed: None,
            standing: None,
        }
    }

    /// Copies each recent notice not edited yet into its thread, once; the messages it read.
    fn keep_first_notices(&mut self, now: f64) -> Result<Vec<Message>, Error> {
        let channel = self.slack.channel_id(&self.config.channel)?;
        let own = self.slack.own()?;
        let read = self.slack.history(&channel, Some(now - WINDOW))?;
        for message in &read {
            let ts = message.ts();
            if self.done.contains(ts) || !is_notice(message, &own) {
                continue;
            }
            let key = format!("{KEY} {ts}");
            let kept = message.has_replies() && {
                let replies = self.slack.replies(&channel, ts)?;
                replies.iter().any(|reply| reply.recorded() == Some(&key))
            };
            if !kept && message.is_edited() {
                say(&format!(
                    "the notice {ts} was edited before its first notice was kept; its thread holds \
                     the later ones"
                ));
            } else if !kept {
                self.slack
                    .append(&channel, ts, &[first_copy(message)], &key)?;
            }
            self.done.insert(ts.to_owned());
        }
        Ok(read)
    }

    fn round(&mut self, now: f64) -> Result<(), RoundError> {
        let mut read = self.keep_first_notices(now)?;
        // A notice older than a round reads is never read again.
        self.done.retain(|ts| seconds(ts) >= now - WINDOW);
        if self.config.alertmanager.url.is_empty() {
            return Ok(());
        }
        let alertmanager = Alertmanager::at(&self.config.alertmanager)?;
        let groups = Group::posted(&alertmanager.groups()?, &self.site);
        self.listed = Some(self.slack.keep(&Keep {
            channel: &self.config.channel,
            key: OPEN_KEY,
            card: &open_card(&groups, &self.site),
            thread: None,
            record: self.listed.clone(),
            legacy: None,
            pin: true,
            about: Map::new(),
        })?);
        if self.standing.is_none() {
            let channel = self.slack.channel_id(&self.config.channel)?;
            read = self.slack.history(&channel, Some(now - LOOKBACK))?;
            self.standing = Some(BTreeMap::new());
        }
        self.close_ended(now, &read, &groups, &alertmanager)
    }

    /// Closes the messages that say an alert is open while Alertmanager holds no open group for
    /// them, for long enough. Of the messages of one alert and severity the newest carry its open
    /// groups, one each.
    fn close_ended(
        &mut self,
        now: f64,
        read: &[Message],
        groups: &[Group],
        alertmanager: &Alertmanager,
    ) -> Result<(), RoundError> {
        let channel = self.slack.channel_id(&self.config.channel)?;
        let own = self.slack.own()?;
        let standing = self.standing.get_or_insert_default();
        for message in read {
            match says_open(message).filter(|_| is_notice(message, &own)) {
                Some(said) => {
                    let known = standing.entry(message.ts().to_owned());
                    known.or_insert(Standing { said, idle: None });
                }
                None => _ = standing.remove(message.ts()),
            }
        }
        let mut left: HashMap<Said, usize> = HashMap::new();
        for group in groups {
            *left.entry(group.said()).or_default() += 1;
        }
        let mut newest: Vec<String> = standing.keys().cloned().collect();
        newest.sort_by(|a, b| seconds(b).total_cmp(&seconds(a)));
        for ts in newest {
            let Some(own) = standing.get_mut(&ts) else {
                continue;
            };
            if let Some(count) = left.get_mut(&own.said).filter(|count| **count > 0) {
                *count -= 1;
                own.idle = None;
                continue;
            }
            let since = *own.idle.get_or_insert(now);
            if now - since < SETTLE {
                continue;
            }
            let name = own.said.name.clone();
            let message = self.slack.message(&channel, &ts, None)?;
            if let Some(message) = message.filter(|m| says_open(m).is_some()) {
                let why = if groups.iter().any(|group| group.name == name) {
                    "a later message carries this alert"
                } else if alertmanager.names()?.contains(&name) {
                    "acknowledged, or another open alert explains it"
                } else {
                    "the alert has ended"
                };
                let closed = closed(&message, why);
                let (text, blocks) = (message.text(), message.blocks());
                self.slack
                    .update(&channel, &ts, text, blocks, None, Some(&closed))?;
            }
            standing.remove(&ts);
        }
        Ok(())
    }
}

fn say(line: &str) {
    output::say(&format!("alert-notices: {line}"));
}

fn run(words: &[String]) -> Result<u8, Failure> {
    let (path, once) = match words {
        [path] => (path, false),
        [path, word] if word == "once" => (path, true),
        _ => {
            output::say(USAGE);
            return Err(Failure::Exit(CANNOT_RUN));
        }
    };
    let mut service = Service::new(Config::load(path)?);
    loop {
        let status = match service.round(time::now()) {
            Ok(()) => OK,
            Err(RoundError::Slack(Error::Host(
                stop @ (Failure::Stopped { .. } | Failure::Closed),
            ))) => return Err(stop),
            // One failed round must not stop the next.
            Err(error) => {
                say(&format!("a round failed: {error}"));
                UNKNOWN
            }
        };
        if once {
            return Ok(status);
        }
        signals::sleep(EVERY)?;
    }
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "as every program's main takes them"
)]
pub(crate) fn main(words: Vec<String>) -> ExitCode {
    ct_cli::run_main("alert-notices", || run(&words))
}

#[cfg(test)]
mod tests {
    use super::*;
    use ct_text::json::object;

    fn copy(title: &str, text: &str, key: Option<&str>) -> Message {
        let attachment = object([
            ("title", title.into()),
            ("text", text.into()),
            ("footer", FOOTER.into()),
        ]);
        let payload = object([("key", key.map(str::to_owned).into())]);
        let mark = object([
            ("event_type", "cluster_record".into()),
            ("event_payload", payload),
        ]);
        Message(object([
            ("bot_id", "B1".into()),
            ("attachments", Json::List(vec![attachment])),
            ("metadata", if key.is_some() { mark } else { Json::Null }),
        ]))
    }

    /// The record of the first notice, its mention left out, is what the first repeat repeats; a
    /// change is kept, and what repeats it after goes.
    #[test]
    fn a_repeat_goes_and_each_change_stays() {
        let own = Own {
            bot: "B1".to_owned(),
            ..Own::default()
        };
        let person = Message(object([("bot_id", Json::Null), ("text", "x".into())]));
        let thread = [
            copy("Down (2)", "n1, n2", Some("alert-first 1")),
            copy("Down (2)", "<!subteam^S1> n1, n2", None),
            person,
            copy("Down (2)", "<!subteam^S1> n1, n2", None),
            copy("Down (1)", "<!subteam^S1> n1", None),
            copy("Down (1)", "<!subteam^S1> n1", None),
            copy("Resolved", "n1", None),
        ];
        let found = repeats(&thread, &own);
        let expected = [&thread[1], &thread[3], &thread[5]];
        assert_eq!(found, expected);
    }
}
