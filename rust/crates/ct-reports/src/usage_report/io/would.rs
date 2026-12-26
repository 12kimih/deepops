//! What the rule would have done where it is on report only: each noted once, and the
//! administrators' list of a day.

use ct_notify::cards::{self, Said, Severity};
use ct_notify::slack::text::escape;
use ct_notify::slack::{Class, Post, Slack};
use ct_site::enforcement::Mode;
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{round_to, truncate};
use ct_usage::io_report::{Person, Source, What, percent};

use super::super::{Reports, journal, moment, went_on};
use super::{RULE, State, host, named};

/// The day of a record.
fn day_of(record: &Json) -> String {
    let at = record.get("t").as_float().unwrap_or(0.0);
    time::day(time::local(truncate(at)))
}

/// The administrators' list of what the rule would have cancelled on a day, as an alert's message
/// reads; None for nothing.
fn would_text(would: &Map, day: &str) -> Option<(String, Vec<Json>)> {
    let mut rows: Vec<(f64, String, String, String, f64)> = would
        .iter()
        .map(|(_, record)| record)
        .filter(|record| matches!(record, Json::Map(_)) && day_of(record) == day)
        .map(|record| {
            let text = |key: &str| record.get(key).text().to_owned();
            let number = |key: &str| record.get(key).as_float().unwrap_or(0.0);
            (
                number("t"),
                text("user"),
                text("what"),
                text("mount"),
                number("share"),
            )
        })
        .collect();
    if rows.is_empty() {
        return None;
    }
    rows.sort_by(|a, b| {
        let names = (&a.1, &a.2, &a.3).cmp(&(&b.1, &b.2, &b.3));
        a.0.total_cmp(&b.0).then(names).then(a.4.total_cmp(&b.4))
    });
    let lines = rows.iter().map(|(at, user, what, mount, share)| {
        let (at, user, what) = (moment(*at), escape(user), escape(what));
        format!("- {at} {user}: {what}, {} of `{mount}`", percent(*share))
    });
    let now = format!("\n{}", lines.collect::<Vec<_>>().join("\n"));
    let said = Said {
        effect: "The shared storage was slow for everybody while it lasted. The I/O rule only reports here.",
        now: &now,
        todo: "Ask these people to spread their I/O, or let the rule act.",
        ..Said::default()
    };
    let what = format!("Heavy I/O on {day}, nothing cancelled");
    Some(cards::call(Severity::Info, &what, &said))
}

impl Reports<'_> {
    /// Notes once what a cancel on report only would have taken: for the administrators' list.
    pub(super) fn note_reports(
        &self,
        sources: &[Source],
        person: &Person,
        would: &mut Map,
        now: f64,
    ) {
        for source in sources {
            if self.mode_of_source(source) == Mode::Enforce || would.contains_key(&source.id()) {
                continue;
            }
            let what = match source.what {
                What::Job(_) => named(source),
                _ => format!("{} on {}", named(source), host(source)),
            };
            journal(&format!(
                "would have cancelled {what} of {} ({RULE}, on report only): {} of {}",
                person.user,
                percent(source.share),
                person.mount
            ));
            let record = object([
                ("t", truncate(now).into()),
                ("user", person.user.as_str().into()),
                ("mount", person.mount.as_str().into()),
                ("share", round_to(source.share, 4).into()),
                ("what", what.into()),
            ]);
            would.insert(source.id(), record);
        }
    }

    /// Posts the day before's list of what a cancel on report only would have done, at the first run
    /// of a day; the day the state is of from then on.
    pub(super) fn list_would(
        &self,
        slack: &mut Slack,
        state: &mut State,
        now: f64,
        failures: &mut Vec<String>,
    ) -> Result<String, Failure> {
        let today = time::day(time::local(truncate(now)));
        let before = state.day.get("day").unwrap_or(&Json::Null);
        let before = match before.text() {
            "" => return Ok(today),
            before if before == today => return Ok(today),
            before => before.to_owned(),
        };
        let channel = &self.config.admin_channel;
        if let Some((text, blocks)) = would_text(&state.would, &before)
            && !channel.is_empty()
            && (self.config.medium == ct_notify::notices::Medium::Slack || slack.has_token())
        {
            let posted = slack.post(&Post {
                channel,
                text: &text,
                blocks: &blocks,
                class: Some(Class::Report),
                ..Post::default()
            });
            let posted = went_on(posted.map_err(Failure::from), failures, |why| {
                format!("posting the day's list of cancels on report only: {why}")
            })?;
            if posted.is_none() {
                return Ok(before);
            }
        }
        state.would.retain(|_, record| day_of(record) >= today);
        Ok(today)
    }
}
