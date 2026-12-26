//! What the runs post, and where: the client of a run, a person's message, a message kept in the
//! status channel, and a preview in the place asked for.

use ct_notify::cards::{self, PINNED_REPORTS, Report};
use ct_notify::slack::{
    Class, Counts, DailyLog, Dm, Error as SlackError, Keep, Message, Page, PinKind, Post, Record,
    Setup, Slack,
};
use ct_site::rules::{Rule, by_id};
use ct_sys::exits::Failure;
use ct_sys::time;
use ct_text::json::Map;
use indexmap::IndexMap;

use super::{
    DAY_KEY, DISK_KEY, MONTH_KEY, PIN_LOOKBACK, PROGRAM, Reports, SLACK_BUDGET, WEEK_KEY, is_member,
};

impl Reports<'_> {
    /// The Slack client of a run: its messages to people logged for the administrators, counted,
    /// and each action they are of kept for its person; a preview keeps nothing.
    pub(super) fn client(&self) -> Slack {
        let config = self.config;
        let log = &config.log_channel;
        let places = [
            (self.channel(), "status"),
            (&*config.admin_channel, "admin"),
            (&**log, "admin"),
        ];
        let mut roles: IndexMap<&str, &str> = IndexMap::new();
        for (channel, role) in places
            .into_iter()
            .filter(|(channel, _)| !channel.is_empty())
        {
            roles.insert(channel, role);
        }
        let places = roles.into_iter();
        let places = places.map(|(channel, role)| (channel.to_owned(), role.to_owned()));
        let metrics = &config.dm_metrics;
        Slack::new(
            &config.token,
            Setup {
                tells: config.medium.tells(),
                dry_run: self.asked.dry_run,
                log: (!log.is_empty()).then(|| DailyLog::of_notices(log)),
                counts: (!metrics.is_empty()).then(|| Counts::new(metrics, PROGRAM)),
                ledger: config.ledger.clone().filter(|_| self.asked.to.is_none()),
                places: places.collect(),
                budget: Some(SLACK_BUDGET),
                admins: config.admin_mention.clone(),
                ..Setup::default()
            },
        )
    }

    /// Who a person is on Slack.
    pub(super) fn member(
        &self,
        slack: &mut Slack,
        users: &mut Map,
        login: &str,
    ) -> Result<String, SlackError> {
        let config = self.config;
        slack.member(login, &config.members, &config.email_domain, users)
    }

    /// Tells a person of what rules did, in one message; an error for one it did not reach.
    pub(super) fn send(
        &self,
        slack: &mut Slack,
        users: &mut Map,
        login: &str,
        kind: &str,
        parts: &[(&str, &str)],
        events: &[(String, String)],
    ) -> Result<(), SlackError> {
        let member = self.member(slack, users, login)?;
        Self::send_to(slack, (login, &member), kind, parts, events)
    }

    /// [`Reports::send`], to a login whose member is known.
    pub(super) fn send_to(
        slack: &mut Slack,
        (login, member): (&str, &str),
        kind: &str,
        parts: &[(&str, &str)],
        events: &[(String, String)],
    ) -> Result<(), SlackError> {
        let rules: Vec<(&Rule, &str)> = parts
            .iter()
            .filter_map(|(rule, text)| Some((by_id(rule)?, *text)))
            .collect();
        let (text, blocks) = cards::notices(&rules);
        slack.dm(&Dm {
            member,
            login,
            kind,
            text: &text,
            blocks: &blocks,
            events,
            ..Dm::default()
        })?;
        Ok(())
    }

    /// Has the newest of each report stand pinned in the status channel and nothing older, none of
    /// a report this cluster does not run: after every report, so whatever went wrong with a pin the
    /// next run puts right.
    pub(super) fn pin_reports(&self, slack: &mut Slack, kept: &Record) -> Result<(), Failure> {
        let runs = self.config.reports.as_deref();
        let is_on = |run: &str| runs.is_none_or(|runs| runs.iter().any(|on| on == run));
        let titles = PINNED_REPORTS.map(Report::titles);
        let kinds = PINNED_REPORTS.iter().zip(&titles);
        let kinds = kinds.map(|(report, titles)| {
            let (family, run) = match report {
                Report::Usage => (DAY_KEY, "hourly"),
                Report::Disk => (DISK_KEY, "disk"),
                Report::Weekly => (WEEK_KEY, "weekly"),
                Report::Monthly => (MONTH_KEY, "monthly"),
            };
            PinKind {
                family,
                is_on: is_on(run),
                titles,
            }
        });
        let kinds: Vec<PinKind<'_>> = kinds.collect();
        slack.pin_newest(&kept.channel, &kinds, time::now() - PIN_LOOKBACK)?;
        Ok(())
    }

    pub(super) fn keep(
        &self,
        slack: &mut Slack,
        key: &str,
        card: &Page,
        thread: Option<&[Page]>,
        record: Option<Record>,
        about: Map,
    ) -> Result<Record, Failure> {
        self.keep_with(slack, key, card, thread, record, about, None)
    }

    #[expect(clippy::too_many_arguments, reason = "what a kept message is made of")]
    pub(super) fn keep_with(
        &self,
        slack: &mut Slack,
        key: &str,
        card: &Page,
        thread: Option<&[Page]>,
        record: Option<Record>,
        about: Map,
        legacy: Option<&dyn Fn(&Message) -> bool>,
    ) -> Result<Record, Failure> {
        let kept = slack.keep(&Keep {
            channel: self.channel(),
            key,
            card,
            thread,
            record,
            legacy,
            pin: false,
            about,
        });
        Ok(kept?)
    }

    /// Where a preview goes: an operator's own messages, or a channel; None for no preview.
    pub(super) fn preview_channel(&self, slack: &mut Slack) -> Result<Option<String>, Failure> {
        match &self.asked.to {
            Some(to) if is_member(to) => Ok(Some(slack.dm_channel(to)?)),
            to => Ok(to.clone()),
        }
    }

    /// Posts a text where a preview goes.
    pub(super) fn preview_text(&self, slack: &mut Slack, text: &str) -> Result<(), Failure> {
        let channel = self.preview_channel(slack)?.unwrap_or_default();
        slack.post(&Post {
            channel: &channel,
            text,
            class: Some(Class::Report),
            ..Post::default()
        })?;
        Ok(())
    }

    /// Posts a card and its thread where a preview goes, else in the status channel.
    pub(super) fn post_thread(
        &self,
        slack: &mut Slack,
        card: &Page,
        thread: &[Page],
    ) -> Result<String, Failure> {
        let channel = self.preview_channel(slack)?;
        let channel = channel.unwrap_or_else(|| self.channel().to_owned());
        let ts = slack.post(&Post {
            channel: &channel,
            text: &card.text,
            blocks: &card.blocks,
            class: Some(Class::Report),
            ..Post::default()
        })?;
        for page in thread {
            slack.post(&Post {
                channel: &channel,
                text: &page.text,
                blocks: &page.blocks,
                thread_ts: Some(&ts),
                ..Post::default()
            })?;
        }
        Ok(ts)
    }
}
