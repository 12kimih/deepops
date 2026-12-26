//! The people whose new logins a login node refuses: told when it starts, once for every node at
//! once, and again only after no block of theirs was seen for a while.

use std::collections::BTreeSet;

use ct_notify::notices::due;
use ct_prom::api::{At, Error};
use ct_sys::exits::Failure;
use ct_sys::time::{self, OtherDay};
use ct_text::Json;
use ct_text::json::Map;
use ct_text::number::{float, truncate};
use ct_usage::disk_report::series;
use ct_usage::ssh_rate::refused_text;
use indexmap::IndexMap;

use super::kept::Kept;
use super::{Reports, STANDING, joined, reached, went_on};

const RULE: &str = "ssh-rate";

/// Someone refused on a host.
struct Refused {
    key: String,
    user: String,
    text: String,
}

/// The figure of each host.
fn by_host(found: ct_usage::disk_report::Series<0>) -> IndexMap<String, f64> {
    found
        .into_iter()
        .map(|((host, []), value)| (host, value))
        .collect()
}

impl Reports<'_> {
    fn refused(&self, now: f64) -> Result<Vec<Refused>, Error> {
        let prometheus = self.prometheus();
        let of_people = |metric: &str| series(&prometheus, metric, ["user"], At::Now);
        let of_hosts = |metric: &str| series(&prometheus, metric, [], At::Now).map(by_host);
        let counts = of_people("ssh_rate_new_sessions")?;
        let levels = of_hosts("ssh_rate_refuse_sessions")?;
        let windows = of_hosts("ssh_rate_window_seconds")?;
        let mut starts = of_people("ssh_rate_block_start_seconds")?;
        let untils = of_people("ssh_rate_blocked_until_seconds")?;
        let place =
            |(host, [user]): &(String, [String; 1])| (self.site.host_key(host), user.clone());
        starts.sort_by_cached_key(|who, _| place(who));
        let local = |at: f64| time::local(truncate(at));
        let each = starts.into_iter().map(|(who, start)| {
            let until = untils.get(&who).copied().unwrap_or(float(truncate(start)));
            let until = time::moment(local(until), local(now), OtherDay::Date);
            let whole = |of: Option<&f64>| of.map_or(0, |value| truncate(*value));
            let count = whole(counts.get(&who));
            let (host, [user]) = who;
            let level = whole(levels.get(&host));
            let window = truncate(windows.get(&host).copied().unwrap_or(0.0)).div_euclid(60);
            let whole = |figure: i64| usize::try_from(figure).unwrap_or(0);
            let text = refused_text(window, whole(count.max(level)), whole(level), &until);
            Refused {
                key: format!("ssh block {host} {user}"),
                text: format!("`{host}` {text}"),
                user,
            }
        });
        Ok(each.collect())
    }

    /// Tells each person refused, in one message of every login node.
    pub(super) fn ssh(&self) -> Result<(), Failure> {
        if !self.config.ssh_rate {
            return Ok(());
        }
        let now = time::now();
        let refused = self.refused(now)?;
        let mut slack = self.client();
        let kept = Kept::beside(self, "ssh.json")?;
        let (mut users, mut told) = (kept.map("users"), kept.map("told"));
        // A warning has no notice any more.
        told.retain(|key, _| !key.starts_with("ssh warn "));
        let keys: Vec<&str> = refused.iter().map(|refused| refused.key.as_str()).collect();
        let new = due(&keys, &mut told, &now.into(), STANDING);
        let new: BTreeSet<&str> = new.into_iter().collect();
        if self.asked.to.is_some() {
            for one in &refused {
                self.preview_text(&mut slack, &one.text)?;
            }
            return Ok(());
        }
        if self.asked.dry_run {
            return Ok(());
        }
        let mut people: IndexMap<&str, Vec<&Refused>> = IndexMap::new();
        for one in refused.iter().filter(|one| new.contains(one.key.as_str())) {
            people.entry(&one.user).or_default().push(one);
        }
        let mut failures = Vec::new();
        let save = |users: &Map, told: &Map| {
            let map = |map: &Map| Json::Map(map.clone());
            kept.save_as([("users", map(users)), ("told", map(told))])
        };
        for (user, own) in people {
            let texts: Vec<&str> = own.iter().map(|one| one.text.as_str()).collect();
            let events: Vec<(String, String)> = own
                .iter()
                .map(|one| (RULE.to_owned(), one.key.clone()))
                .collect();
            let text = texts.join("\n");
            let parts = [(RULE, text.as_str())];
            let sent = self.send(&mut slack, &mut users, user, "ssh", &parts, &events);
            let done = reached(sent).and_then(|sent| {
                if sent.is_some() {
                    for one in own {
                        told.insert(one.key.as_str(), truncate(now).into());
                    }
                    // As each is told, so that a run that ends here tells nobody again.
                    save(&users, &told)?;
                }
                Ok(())
            });
            went_on(done, &mut failures, |why| {
                format!("notifying {user}: {why}")
            })?;
        }
        save(&users, &told)?;
        joined(&failures)
    }
}
