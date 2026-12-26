//! job-notice: Slurm's `MailProg`, which tells a job's own user of it by a Slack DM instead of mail.
//!
//! slurmctld runs it once per event of a job that asked (`--mail-type`), with the job in its
//! environment. `--mail-user` may name anyone, so it is never whom it tells. Notices close
//! together are one message, each later one added to it, the jobs past the first [`SHOWN`] in its
//! thread, so a burst of jobs is one message and none is dropped. A job the cluster cancelled
//! under one of its rules gets none here: the rule's own message told of it.
//!
//! Nothing here fails a job: what Slack refuses is said on standard error, for slurmctld's log.

use std::collections::BTreeMap;
use std::env;
use std::ffi::OsString;
use std::fs;
use std::os::unix::fs::DirBuilderExt as _;
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

use ct_site::config::{self, Keys, Kind};
use ct_slurm::read::Slurm;
use ct_slurm::{acting, states};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::files::{self, Hold};
use ct_sys::kept::{self, Leave};
use ct_sys::{output, time};
use ct_term::measure::span;
use ct_text::i18n::Language;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::text::{of_file, rstrip, strip};
use ct_text::{Json, json, number};

use crate::notices::Medium;
use crate::slack::text::escape;
use crate::slack::{Counts, Dm, Error, Log, Sent, Setup, Slack, Undelivered};

const NAME: &str = "job-notice";
const USAGE: &str = "usage: job-notice CONFIG.json -s SUBJECT RECIPIENT";
/// The jobs of a message, and of each reply under it.
const SHOWN: usize = 15;
/// How long a notice waits for the ones before it, each of which holds the state while it speaks
/// with Slack. A burst of hundreds of jobs ending takes minutes at the rate Slack takes them; while
/// Slack hangs, every job that ends would add a waiting process on the controller.
const LOCK_WAIT: Duration = Duration::from_secs(600);
/// Where the state keeps the member IDs it looked up, beside the people's messages.
const MEMBERS: &str = "_members";

const KEYS: Keys<'_> = Keys {
    needed: &[
        ("token_file", Kind::Text),
        ("members", Kind::Map),
        ("email_domain", Kind::Text),
        ("state_file", Kind::Text),
        ("coalesce_seconds", Kind::Whole),
        ("prefs_file", Kind::Text),
    ],
    optional: &[
        ("dry_run", Kind::Flag),
        ("dm_metrics", Kind::Text),
        ("notify_medium", Kind::Text),
    ],
    retired: &[],
};

struct Config {
    token_file: String,
    /// A login's Slack ID or address.
    members: Map,
    /// The site's domain.
    domain: String,
    state_file: String,
    /// How long after a message's first job a later one is added to it, in seconds.
    window: f64,
    preferences: String,
    dry_run: bool,
    counts: String,
    medium: Medium,
}

impl Config {
    fn load(path: &str) -> Result<Self, config::Error> {
        let config = Json::Map(config::require(path, KEYS)?);
        let text = |key: &str| config.get(key).text().to_owned();
        let medium = match config.find("notify_medium") {
            Some(medium) => Medium::read(medium, path)?,
            None => Medium::Slack,
        };
        Ok(Config {
            token_file: text("token_file"),
            members: config.get("members").as_map().cloned().unwrap_or_default(),
            domain: text("email_domain"),
            state_file: text("state_file"),
            window: config.get("coalesce_seconds").as_float().unwrap_or(0.0),
            preferences: text("prefs_file"),
            dry_run: config.get("dry_run").truthy(),
            counts: text("dm_metrics"),
            medium,
        })
    }

    /// Whether a person turned their notices off.
    fn is_muted(&self, login: &str) -> bool {
        // A preferences file that is not there, or damaged, mutes nobody.
        let text = fs::read_to_string(&self.preferences).unwrap_or_default();
        let preferences = json::parse(&text).unwrap_or_default();
        let muted = preferences.get("muted").items();
        muted.iter().any(|one| one.as_str() == Some(login))
    }
}

/// The variables slurmctld describes a job by.
type Job = BTreeMap<String, String>;

fn of<'a>(job: &'a Job, name: &str) -> &'a str {
    job.get(name).map(String::as_str).unwrap_or_default()
}

/// The login a recipient names: a bare one, or one at the site's domain.
fn recipient_login<'a>(recipient: &'a str, domain: &str) -> &'a str {
    match recipient.split_once('@') {
        Some((_, at)) if !at.is_empty() && at != domain => "",
        Some((login, _)) => login,
        None => recipient,
    }
}

/// Slurm's elapsed time ([D-][HH:]MM:SS) in seconds; None for what is none.
fn seconds(text: &str) -> Option<i64> {
    let (days, rest) = text.rsplit_once('-').unwrap_or(("", text));
    let mut total: i64 = 0;
    for field in rest.split(':') {
        total = total
            .checked_mul(60)?
            .checked_add(number::parse_int(field)?)?;
    }
    let days = match days {
        "" => 0,
        days => number::parse_int(days)?,
    };
    days.checked_mul(86400)?.checked_add(total)
}

/// One job's line: its ID and name, then its state, its run time and a failing exit code.
fn line(job: &Job) -> String {
    let id = job.get("SLURM_JOB_ID").map_or("?", String::as_str);
    let head = format!("`{}` {}", escape(id), escape(of(job, "SLURM_JOB_NAME")));
    let head = rstrip(&head);
    let state = match of(job, "SLURM_JOB_STATE") {
        "" => of(job, "SLURM_JOB_MAIL_TYPE"),
        state => state,
    };
    let ran = of(job, "SLURM_JOB_RUN_TIME");
    let ran = seconds(ran).map_or_else(
        || ran.to_owned(),
        |ran| format!("{} 실행", span(ran, Language::Korean)),
    );
    let mut parts = vec![states::state_ko(state).to_owned(), ran];
    let code = of(job, "SLURM_JOB_EXIT_CODE_MAX");
    if !matches!(code, "" | "0") {
        parts.push(format!("종료 코드 {code}"));
    }
    parts.retain(|part| !part.is_empty());
    if parts.is_empty() {
        head.to_owned()
    } else {
        format!("{head}: {}", parts.join(", "))
    }
}

/// Whether the cluster cancelled the job under a rule that told its owner, by a mark only an
/// administrator may set. slurmctld is asked only of a cancelled job, and where it cannot be, the
/// notice goes.
fn told_by_a_rule(job: &Job) -> bool {
    let id = of(job, "SLURM_JOB_ID");
    if of(job, "SLURM_JOB_STATE") != "CANCELLED" || id.is_empty() {
        return false;
    }
    match acting::records(&Slurm::from_env(), id) {
        Ok(jobs) => acting::with_id(id, &jobs)
            .is_some_and(|job| states::rule_cancelled(job.get("admin_comment").text())),
        Err(error) => {
            output::say(&format!(
                "job-notice: job {id}: its AdminComment not read ({error}); notice sent"
            ));
            false
        }
    }
}

fn bullets(lines: &[String]) -> String {
    let lines = lines.iter().map(|line| format!("- {line}"));
    lines.collect::<Vec<_>>().join("\n")
}

/// The message for some jobs: a bullet for each of the first, and how many more its thread has.
fn render(lines: &[String]) -> String {
    let (first, rest) = lines.split_at(lines.len().min(SHOWN));
    let more = if rest.is_empty() {
        String::new()
    } else {
        format!("\n나머지 {}건: 스레드", rest.len())
    };
    format!("**잡 알림**\n{}{more}", bullets(first))
}

/// The replies under it: every job past the first, in order.
fn replies(lines: &[String]) -> Vec<String> {
    let rest = lines.get(SHOWN..).unwrap_or_default();
    rest.chunks(SHOWN).map(bullets).collect()
}

/// A person's open message, as the state file keeps it.
struct Open {
    channel: String,
    ts: String,
    /// When its first job was told, as it stands there.
    first: Json,
    lines: Vec<String>,
    /// The times of its replies; None for one never added to.
    replies: Option<Vec<String>>,
}

impl Open {
    fn read(entry: &Json) -> Self {
        let texts = |list: &Json| -> Vec<String> {
            let items = list.items().iter();
            items.map(|item| item.text().to_owned()).collect()
        };
        Open {
            channel: entry.get("channel").text().to_owned(),
            ts: entry.get("ts").text().to_owned(),
            first: entry.get("first").clone(),
            lines: texts(entry.get("lines")),
            replies: entry.find("replies").map(texts),
        }
    }

    fn to_json(&self) -> Json {
        let mut entry = object([
            ("channel", self.channel.as_str().into()),
            ("ts", self.ts.as_str().into()),
            ("first", self.first.clone()),
            ("lines", self.lines.clone().into()),
        ]);
        if let (Json::Map(entry), Some(replies)) = (&mut entry, &self.replies) {
            entry.insert("replies", replies.clone().into());
        }
        entry
    }
}

/// Whom a notice is for.
struct Person<'a> {
    member: &'a str,
    login: &'a str,
}

/// Sends a message of the person's own business: in the journal, not logged for the
/// administrators. A dry run's is a placeholder, so that a preview still shows how the next job
/// joins the open message; nothing acts on a job notice.
fn send(
    slack: &mut Slack,
    to: &Person<'_>,
    text: &str,
    thread_ts: Option<&str>,
) -> Result<Sent, Error> {
    let sent = slack.dm(&Dm {
        member: to.member,
        login: to.login,
        kind: "job",
        text,
        log: Log::Not,
        thread_ts,
        ..Dm::default()
    });
    match sent {
        Err(Error::NotDelivered {
            why: Undelivered::DryRun,
            ..
        }) => Ok(Sent {
            channel: slack.dm_channel(to.member)?,
            ts: "dry-run".to_owned(),
        }),
        sent => sent,
    }
}

/// Adds a job to an open message, and to its thread what it does not list. What was done of it
/// stands in the entry, also where Slack refused the rest.
fn add(slack: &mut Slack, open: &mut Open, to: &Person<'_>, text: String) -> Result<(), Error> {
    open.lines.push(text);
    let shown = render(&open.lines);
    slack.update(&open.channel, &open.ts, &shown, &[], None, None)?;
    let thread = replies(&open.lines);
    let posted = open.replies.get_or_insert_default();
    let Some(last) = thread.last() else {
        return Ok(());
    };
    if thread.len() > posted.len() {
        posted.push(send(slack, to, last, Some(&open.ts))?.ts);
    } else if let Some(ts) = posted.last() {
        slack.update(&open.channel, ts, last, &[], None, None)?;
    }
    Ok(())
}

/// Posts a new message, or adds to the person's open one, and brings the state up to date.
fn deliver(
    slack: &mut Slack,
    state: &mut Map,
    to: &Person<'_>,
    text: String,
    now: f64,
    window: f64,
) -> Result<(), Error> {
    let open = state.get(to.member).filter(|open| open.truthy());
    let first = open.and_then(|open| open.get("first").as_float());
    let (entry, done) = match (open, first) {
        (Some(open), Some(first)) if now - first < window => {
            let mut open = Open::read(open);
            let done = add(slack, &mut open, to, text);
            (open, done)
        }
        _ => {
            let lines = vec![text];
            let sent = send(slack, to, &render(&lines), None)?;
            let open = Open {
                channel: sent.channel,
                ts: sent.ts,
                first: now.into(),
                lines,
                replies: None,
            };
            (open, Ok(()))
        }
    };
    state.insert(to.member, entry.to_json());
    done
}

/// Tells the job's user, holding the state file so that jobs ending at once are one message. What
/// Slack refused (the reply under a message it had just taken) is in the state's lines, which are
/// kept all the same: the next job's notice brings it.
fn tell(config: &Config, slack: &mut Slack, login: &str, job: &Job) -> Result<(), Error> {
    let path = Path::new(&config.state_file);
    let directory = path.parent().unwrap_or(Path::new("."));
    let mut builder = fs::DirBuilder::new();
    let made = builder.recursive(true).mode(0o700).create(directory);
    made.map_err(|error| Failure::file(directory, error))?;
    let _held = match files::hold(path, NAME, Some(LOCK_WAIT))? {
        Hold::Ours(held) => held,
        Hold::Theirs(holder) => {
            let (path, wait) = (path.display(), LOCK_WAIT.as_secs());
            let why = format!("notice not sent: {path} is still held after {wait} s by {holder}");
            return Err(Failure::NoAnswer(why).into());
        }
    };

    let now = time::now();
    let (mut state, leave) = kept::take(path, NAME, "the notice is a message of its own")?;
    // Each person's open message ends with the window; the member IDs have a time of their own.
    state.retain(|key, entry| {
        let first = entry.get("first").as_float().unwrap_or(0.0);
        key.starts_with('_') || now - first < config.window
    });
    let mut cache = match state.get(MEMBERS) {
        Some(Json::Map(cache)) => cache.clone(),
        _ => Map::new(),
    };
    let member = slack.member(login, &config.members, &config.domain, &mut cache);
    state.insert(MEMBERS, Json::Map(cache));
    let told = member.and_then(|member| {
        if member.is_empty() {
            return Ok(());
        }
        let to = Person {
            member: &member,
            login,
        };
        deliver(slack, &mut state, &to, line(job), now, config.window)
    });
    if leave == Leave::Write && !matches!(told, Err(Error::Host(_))) {
        let text = dumps(&Json::Map(state), Style::default());
        files::write_atomic(path, &text, 0o600)?;
    }
    told
}

fn run(words: &[String]) -> Result<u8, Failure> {
    let [path, option, .., recipient] = words else {
        return Err(usage());
    };
    if words.len() < 4 || option != "-s" {
        return Err(usage());
    }
    let config = Config::load(path)?;
    if !config.medium.makes(false) {
        return Ok(OK);
    }
    let token = match config.token_file.as_str() {
        "" => String::new(),
        file => {
            let bytes = fs::read(file).map_err(|error| Failure::file(file, error))?;
            of_file(bytes).map_err(|why| Failure::NoAnswer(format!("{file}: {why}")))?
        }
    };
    let token = strip(&token);
    let words = |word: OsString| word.to_string_lossy().into_owned();
    let variables =
        env::vars_os().filter(|(name, _)| name.as_encoded_bytes().starts_with(b"SLURM_"));
    let job: Job = variables
        .map(|(name, value)| (words(name), words(value)))
        .collect();
    // --mail-user, the recipient, may name anyone: the job's own user goes before it.
    let login = match of(&job, "SLURM_JOB_USER") {
        "" => recipient_login(recipient, &config.domain),
        user => user,
    };
    if token.is_empty() || login.is_empty() || config.is_muted(login) || told_by_a_rule(&job) {
        return Ok(OK);
    }
    let counts = Some(&config.counts).filter(|path| !path.is_empty());
    let mut slack = Slack::new(
        token,
        Setup {
            tells: config.medium.tells(),
            dry_run: config.dry_run,
            counts: counts.map(|path| Counts::new(path, "job-notice")),
            ..Setup::default()
        },
    );
    match tell(&config, &mut slack, login, &job) {
        Err(Error::Host(failure)) => Err(failure),
        Err(error) => {
            output::say(&format!("job-notice: {error}"));
            Ok(OK)
        }
        Ok(()) => Ok(OK),
    }
}

fn usage() -> Failure {
    output::say(USAGE);
    Failure::Exit(CANNOT_RUN)
}

#[expect(
    clippy::needless_pass_by_value,
    reason = "as every program's main takes them"
)]
pub(crate) fn main(words: Vec<String>) -> ExitCode {
    ct_cli::run_main(NAME, || run(&words))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_jobs_time_is_read_as_slurm_writes_it() {
        let read = ["59", "01:02:03", "2-03:04:05", "INVALID", ""].map(seconds);
        assert_eq!(read, [Some(59), Some(3723), Some(183_845), None, None]);
    }

    #[test]
    fn a_long_burst_keeps_every_job() {
        let lines: Vec<String> = (0..32).map(|n| format!("job {n}")).collect();
        let shown = render(&lines) + &replies(&lines).join("\n");
        assert!(
            lines
                .iter()
                .all(|line| shown.contains(&format!("- {line}")))
        );
        assert_eq!(replies(&lines).len(), 2);
    }
}
