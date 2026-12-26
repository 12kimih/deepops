//! What is open, as a group of Alertmanager's and as the title of a message have it.

use std::collections::BTreeSet;

use ct_site::Site;
use ct_sys::time;
use ct_text::Json;
use ct_text::chars::is_space;
use ct_text::text::rstrip;

use super::shown;
use crate::alertmanager::unix;
use crate::emoji::Alert;
use crate::slack::text::escape;
use crate::slack::{Message, Page};
use crate::{cards, rich};

/// How much the pinned list shows: rows, and the hosts of one.
const OPEN_ROWS: usize = 40;
const OPEN_HOSTS: usize = 8;
/// What the receivers that post to the channel begin with; the others' alerts are the heartbeat
/// and what a person is told.
const RECEIVER: &str = "slack";

/// An alert as a message's title and a group both have it: what the two are matched by.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub(super) struct Said {
    pub(super) name: String,
    critical: bool,
}

/// A group of alerts Alertmanager holds open for the channel.
pub(super) struct Group {
    pub(super) name: String,
    /// Each alert's severity is critical, or one's is.
    all_critical: bool,
    any_critical: bool,
    count: usize,
    /// The hosts it is on, in the site's order.
    hosts: Vec<String>,
    /// When its oldest alert began, as a Unix time.
    since: i64,
}

impl Group {
    /// The groups that are posted to the channel.
    pub(super) fn posted(groups: &[Json], site: &Site) -> Vec<Self> {
        let here = groups.iter().filter(|group| {
            let receiver = group.dig(&["receiver", "name"]).text();
            !group.get("alerts").items().is_empty() && receiver.starts_with(RECEIVER)
        });
        here.map(|group| Group::read(group, site)).collect()
    }

    fn read(group: &Json, site: &Site) -> Self {
        let alerts = group.get("alerts").items();
        let label = |alert: &Json, name: &str| alert.dig(&["labels", name]).text().to_owned();
        let critical = |alert: &Json| label(alert, "severity") == "critical";
        let hosts: BTreeSet<String> = alerts
            .iter()
            .map(|alert| match label(alert, "host") {
                host if host.is_empty() => label(alert, "peer"),
                host => host,
            })
            .filter(|host| !host.is_empty())
            .collect();
        let mut hosts: Vec<String> = hosts.into_iter().collect();
        hosts.sort_by_cached_key(|host| site.host_key(host));
        let began = alerts.iter().filter_map(|a| unix(a.get("startsAt").text()));
        let name = group.dig(&["labels", "alertname"]).text();
        Group {
            name: escape(if name.is_empty() { "?" } else { name }),
            all_critical: alerts.iter().all(critical),
            any_critical: alerts.iter().any(critical),
            count: alerts.len(),
            hosts,
            since: began.min().unwrap_or(0),
        }
    }

    /// Its line in the list: its severity's mark, its name, on which hosts, since when.
    fn row(&self) -> String {
        let severity = if self.any_critical {
            Alert::Critical
        } else {
            Alert::Warning
        };
        let mut row = vec![format!("{} **{}**", severity.mark(), self.name)];
        if self.count > 1 {
            row.push(format!("({})", self.count));
        }
        if !self.hosts.is_empty() {
            let named: Vec<String> = self
                .hosts
                .iter()
                .take(OPEN_HOSTS)
                .map(|h| escape(h))
                .collect();
            row.push(format!("on {}", named.join(", ")));
        }
        let more = self.hosts.len().saturating_sub(OPEN_HOSTS);
        if more > 0 {
            row.push(format!("and {more} more"));
        }
        let since = time::minute(time::local(self.since));
        format!("{}, since {since}", row.join(" "))
    }

    /// The alert as the title of its message says it: critical when each of its alerts is.
    pub(super) fn said(&self) -> Said {
        Said {
            name: self.name.clone(),
            critical: self.all_critical,
        }
    }
}

/// The pinned list of what is open, the critical first, then by name and hosts; nothing in it changes but
/// with the alerts.
pub(super) fn open_card(groups: &[Group], site: &Site) -> Page {
    const NOTE: &str =
        "Each alert is said in this channel once, when it starts; it stays here until it resolves.";
    let hosts = |group: &Group| -> Vec<_> {
        let hosts = group.hosts.iter();
        hosts.map(|host| site.host_key(host)).collect()
    };
    let mut rows: Vec<_> = groups
        .iter()
        .map(|group| {
            let first = (!group.any_critical, group.name.as_str(), hosts(group));
            (first, group.row())
        })
        .collect();
    rows.sort();
    let mut lines: Vec<&str> = rows.iter().map(|(_, row)| row.as_str()).collect();
    lines.truncate(OPEN_ROWS);
    let more = format!("{} more are open.", rows.len().saturating_sub(OPEN_ROWS));
    if rows.len() > OPEN_ROWS {
        lines.push(&more);
    }
    let body = if lines.is_empty() {
        "None.".to_owned()
    } else {
        lines.join("\n")
    };
    let head = cards::titled("open_alerts", "");
    let mut blocks = vec![rich::header(&head)];
    blocks.extend(rich::blocks(&body));
    blocks.push(cards::note(NOTE));
    Page {
        text: format!("{head}: {}", rows.len()),
        blocks,
    }
}

/// A title that says its alert is open, cut after its severity; whether it is critical.
fn open_title(title: &str) -> Option<(bool, &str)> {
    let after = |alert: Alert, word: &str| {
        let rest = title.strip_prefix(alert.mark())?.strip_prefix(word)?;
        Some(rest).filter(|rest| rest.starts_with(|c| !is_space(c)))
    };
    let critical = after(Alert::Critical, " Critical: ").map(|rest| (true, rest));
    critical.or_else(|| after(Alert::Warning, " Warning: ").map(|rest| (false, rest)))
}

/// The alert a notice says is open; None for one whose title says no such thing.
pub(super) fn says_open(notice: &Message) -> Option<Said> {
    let mut titles = notice.attachments().iter().map(|a| a.get("title").text());
    titles.find_map(open_title).map(|(critical, rest)| Said {
        name: rest.split(is_space).next().unwrap_or_default().to_owned(),
        critical,
    })
}

/// The attachments of a notice closed: its title says so, its text as it was and why.
pub(super) fn closed(notice: &Message, why: &str) -> Vec<Json> {
    let mut out = rich::quiet_attachments(&shown(notice));
    for attachment in &mut out {
        let Some((_, rest)) = open_title(attachment.get("title").text()) else {
            continue;
        };
        let title = format!("{} Closed: {rest}", Alert::Resolved.mark());
        let text = rstrip(attachment.get("text").text());
        let text = format!("{text}\n_Closed: {why}._");
        if let Json::Map(attachment) = attachment {
            attachment.insert("title", title.as_str().into());
            attachment.insert("fallback", title.into());
            attachment.insert("color", "good".into());
            attachment.insert("text", text.into());
        }
    }
    out
}
