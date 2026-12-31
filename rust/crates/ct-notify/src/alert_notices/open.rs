//! What is open, as a group of Alertmanager's and as the title of a message have it.

use std::collections::BTreeSet;

use ct_site::Site;
use ct_sys::time;
use ct_text::Json;
use ct_text::chars::is_space;
use ct_text::text::rstrip;

use super::{alert_name, shown};
use crate::alertmanager::unix;
use crate::cards::{self, Severity};
use crate::slack::text::escape;
use crate::slack::{Message, Page};
use crate::{emoji, rich};

/// How much the pinned list shows: rows, and the hosts of one.
const OPEN_ROWS: usize = 40;
const OPEN_HOSTS: usize = 8;
/// What the receivers that post to the channel begin with; the others' alerts are the heartbeat
/// and what a person is told.
const RECEIVER: &str = "slack";
/// The label that says where an alert is, the first it has: the node it is about before the host
/// that saw it.
const WHERE: [&str; 5] = ["node", "target", "peer", "client", "host"];

/// The host an alert is about ([`WHERE`]), empty where it is about none.
pub fn place(alert: &Json) -> &str {
    let mut places = WHERE.iter().map(|name| alert.dig(&["labels", name]).text());
    places.find(|place| !place.is_empty()).unwrap_or_default()
}

/// An alert as its message and a group both have it: what the two are matched by.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub(super) struct Said {
    pub(super) name: String,
    critical: bool,
}

/// A group of alerts Alertmanager holds open for the channel.
pub(super) struct Group {
    pub(super) name: String,
    /// What is wrong, in the words of its message's title.
    title: String,
    /// The worst of its alerts'.
    severity: Severity,
    all_critical: bool,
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
        let is = |alert: &Json, severity: Severity| label(alert, "severity") == severity.key();
        let worst = Severity::ALL
            .into_iter()
            .find(|severity| alerts.iter().any(|alert| is(alert, *severity)));
        let hosts: BTreeSet<&str> = alerts.iter().map(place).collect();
        let named = hosts.into_iter().filter(|host| !host.is_empty());
        let mut hosts: Vec<String> = named.map(str::to_owned).collect();
        hosts.sort_by_cached_key(|host| site.host_key(host));
        let began = alerts.iter().filter_map(|a| unix(a.get("startsAt").text()));
        let name = match group.dig(&["labels", "alertname"]).text() {
            "" => "?",
            name => name,
        };
        let mut titles = alerts
            .iter()
            .map(|alert| alert.dig(&["annotations", "title"]).text());
        let title = titles.find(|title| !title.is_empty());
        Group {
            name: escape(name),
            title: escape(title.unwrap_or(name)),
            severity: worst.unwrap_or(Severity::Warning),
            all_critical: alerts.iter().all(|alert| is(alert, Severity::Critical)),
            count: alerts.len(),
            hosts,
            since: began.min().unwrap_or(0),
        }
    }

    /// Its line in the list: its severity's mark, what is wrong, on which hosts, since when.
    fn row(&self) -> String {
        let mut row = vec![format!("{} **{}**", self.severity.mark(), self.title)];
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

    /// The alert as its message says it: critical when each of its alerts is.
    pub(super) fn said(&self) -> Said {
        Said {
            name: self.name.clone(),
            critical: self.all_critical,
        }
    }
}

/// The pinned list of what is open, the worst first, then by title and hosts; nothing in it changes
/// but with the alerts.
pub(super) fn open_card(groups: &[Group], site: &Site) -> Page {
    let hosts = |group: &Group| -> Vec<_> {
        let hosts = group.hosts.iter();
        hosts.map(|host| site.host_key(host)).collect()
    };
    let mut rows: Vec<_> = groups
        .iter()
        .map(|group| {
            let first = (group.severity, group.title.as_str(), hosts(group));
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
        "No open alerts".to_owned()
    } else {
        lines.join("\n")
    };
    let head = cards::titled("open_alerts", "");
    let mut blocks = vec![rich::header(&head)];
    blocks.extend(rich::blocks(&body));
    Page {
        text: format!("{head}: {}", rows.len()),
        blocks,
    }
}

/// A title that says its alert is open: how bad it is, and what is wrong.
fn open_title(title: &str) -> Option<(Severity, &str)> {
    Severity::ALL.into_iter().find_map(|severity| {
        let rest = title.strip_prefix(severity.mark())?.strip_prefix(' ')?;
        let rest = rest.strip_prefix(severity.word())?.strip_prefix(": ")?;
        let is_said = rest.starts_with(|c| !is_space(c));
        is_said.then_some((severity, rest))
    })
}

/// The alert a notice says is open; None for one whose title says no such thing.
pub(super) fn says_open(notice: &Message) -> Option<Said> {
    notice.attachments().iter().find_map(|attachment| {
        let (severity, _) = open_title(attachment.get("title").text())?;
        let name = alert_name(attachment).filter(|name| !name.is_empty())?;
        Some(Said {
            name: name.to_owned(),
            critical: severity == Severity::Critical,
        })
    })
}

/// The attachments of a notice closed: its title says so, its text as it was and why.
pub(super) fn closed(notice: &Message, why: &str) -> Vec<Json> {
    let mut out = rich::quiet_attachments(&shown(notice));
    for attachment in &mut out {
        let Some((_, rest)) = open_title(attachment.get("title").text()) else {
            continue;
        };
        let title = format!("{} Closed: {rest}", emoji::resolved());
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
