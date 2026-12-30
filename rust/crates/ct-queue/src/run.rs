//! One read of Slurm drawn, or redrawn every few seconds.

use std::collections::{BTreeMap, BTreeSet};
use std::process::ExitCode;
use std::rc::Rc;
use std::time::{Duration, Instant};

use ct_cli::run_main;
use ct_prom::live;
use ct_site::Site;
use ct_slurm::order::SiteOrder;
use ct_slurm::{Error, Kind, Reply, Slurm};
use ct_sys::exits::{Failure, OK, UNKNOWN};
use ct_sys::{accounts, output, time};
use ct_term::live::{Live as Screen, Reader, terminal_size};
use ct_term::palette::Role;
use ct_term::theme::{Theme, piece};
use ct_text::Json;
use ct_text::json::{Style, dumps, object};
use indexmap::IndexSet;

use crate::command::{Request, command};
use crate::model::{Live, Model, Snapshot, View};
use crate::{jobs, quota, reasons, resources, users};

/// The longest wait while Slurm fails or does not answer.
pub(crate) const MAX_BACKOFF: u64 = 60;
/// The longest wait there is, in seconds, some 136 years: a clock holds no time much further on.
const LONGEST: u64 = u32::MAX as u64;
/// How long a watch goes by one read of the accounting database.
const ACCOUNTING_AGE: Duration = Duration::from_secs(60);
/// How long by one of slurm.conf, which changes with a deploy.
const CONFIG_AGE: Duration = Duration::from_secs(3600);

/// What every read goes by.
struct Session {
    request: Request,
    slurm: Slurm,
    site: Site,
    order: SiteOrder,
    /// Replies a watch reads again only once they are old, by their kind and cluster.
    kept: BTreeMap<(&'static str, String), (Instant, Rc<Reply>)>,
    clusters: Option<(Instant, Vec<String>)>,
}

/// A cluster's model, or why it was not read.
type Cluster = (String, Result<Model, Error>);

impl Session {
    /// A read the view goes without where it does not answer: no sacctmgr here, or a database
    /// that is away.
    fn extra(&mut self, kind: Kind, cluster: &str, age: Duration) -> Option<Rc<Reply>> {
        let key = (kind.name(), cluster.to_owned());
        let young = |(read, _): &&(Instant, Rc<Reply>)| read.elapsed() < age;
        if let Some((_, reply)) = self.kept.get(&key).filter(young) {
            return Some(Rc::clone(reply));
        }
        let reply = Rc::new(self.slurm.load_of(kind, cluster).ok()?);
        if self.request.interval.is_some() {
            self.kept.insert(key, (Instant::now(), Rc::clone(&reply)));
        }
        Some(reply)
    }

    /// The clusters a controller serves now; none where the database does not say.
    fn served(&mut self) -> Vec<String> {
        if let Some((read, names)) = &self.clusters
            && read.elapsed() < CONFIG_AGE
        {
            return names.clone();
        }
        let Ok(names) = self.slurm.served() else {
            return Vec::new();
        };
        if self.request.interval.is_some() {
            self.clusters = Some((Instant::now(), names.clone()));
        }
        names
    }

    /// One consistent read of a cluster, "" for this one: three calls of its controller, and
    /// what the view needs beside them.
    fn model(&mut self, cluster: &str) -> Result<Model, Error> {
        let nodes = self.slurm.load_of(Kind::Nodes, cluster)?;
        let partitions = self.slurm.load_of(Kind::Partitions, cluster)?;
        let jobs = self.slurm.load_of(Kind::Jobs, cluster)?;
        let (json, users, teams) = (self.request.json, self.request.users, self.request.teams);
        // The QoS are the same for every cluster of the database.
        let wants_teams = json || (teams && (users || self.request.list.is_some()));
        let qos = if users || wants_teams {
            self.extra(Kind::Qos, "", ACCOUNTING_AGE)
        } else {
            None
        };
        let associations = if wants_teams && qos.is_some() {
            self.extra(Kind::Associations, cluster, ACCOUNTING_AGE)
        } else {
            None
        };
        let config = self.extra(Kind::Config, cluster, CONFIG_AGE);
        let live = if self.request.wants_live() {
            read_live(&prometheus_of(&self.site, cluster))
        } else {
            Live::None
        };
        let me = accounts::me();
        let everything = self.request.all || accounts::is_root();
        let view = View {
            filters: self.request.filters(&me),
            me,
            gres: self.request.gres(),
            title: if cluster.is_empty() {
                self.site.get("title").text()
            } else {
                cluster
            },
            groups: (!everything)
                .then(|| accounts::own_groups().into_iter().collect::<BTreeSet<_>>()),
            pool_order: self.request.pool_order,
            now: time::seconds_now(),
            site: &self.site,
            order: &self.order,
            live,
        };
        Ok(Model::build(
            Snapshot {
                nodes,
                partitions,
                jobs,
                qos,
                associations,
                config,
            },
            view,
        ))
    }

    /// Each cluster -a shows, this one's model among them; one that fails does not fail the
    /// rest. This one alone without -a.
    fn every(&mut self, model: Model) -> Vec<Cluster> {
        let here = model.cluster.clone();
        if !self.request.all {
            return vec![(here, Ok(model))];
        }
        let served = self.served();
        let mut own = Some(model);
        let mut found = Vec::new();
        for name in in_order(&self.site, &here, served) {
            let read = match own.take_if(|_| name == here) {
                Some(model) => Ok(model),
                None => self.model(&name),
            };
            found.push((name, read));
        }
        found
    }

    /// The text of one read, with its exit status: with other clusters, each one's under a
    /// heading that names it, all with the same parts and columns.
    fn frame(&mut self, theme: &Theme) -> Result<(String, u8), Error> {
        let model = self.model("")?;
        // No nodes: Slurm's answer held nothing to show.
        let status = if model.nodes.is_empty() { UNKNOWN } else { OK };
        let shown = self.every(model);
        let several = shown.len() > 1;
        let part = |(name, read): &Cluster| {
            let body = match read {
                Ok(model) => draw(theme, model, &self.request, &self.order),
                Err(error) => said(theme, error),
            };
            if several {
                format!(
                    "{}\n\n{body}",
                    theme.banner(&format!("Cluster {name}"), theme.cols)
                )
            } else {
                body
            }
        };
        let parts: Vec<String> = shown.iter().map(part).collect();
        // A blank line more between clusters than between the parts of one.
        Ok((parts.join(if several { "\n\n" } else { "\n" }), status))
    }

    fn print_json(&mut self) -> Result<u8, Failure> {
        let model = self.model("")?;
        let status = if model.nodes.is_empty() { UNKNOWN } else { OK };
        let mut data = model.to_json();
        if self.request.all {
            let here = model.cluster.clone();
            let others = self
                .every(model)
                .into_iter()
                .filter(|(name, _)| *name != here)
                .map(|(name, read)| match read {
                    Ok(model) => Json::Map(model.to_json()),
                    Err(error) => object([
                        ("cluster", name.into()),
                        ("error", error.to_string().into()),
                    ]),
                });
            data.insert("other_clusters".to_owned(), Json::List(others.collect()));
        }
        let style = Style {
            indent: Some(1),
            ..Style::default()
        };
        output::write(&(dumps(&Json::Map(data), style) + "\n"))?;
        Ok(status)
    }

    /// Redraws every interval, and backs off while Slurm fails or does not answer, so a
    /// struggling or throttling slurmctld is not asked again at full rate.
    fn watch(&mut self, mut theme: Theme, interval: u64) -> Result<u8, Failure> {
        let mut wait = interval;
        let mut screen = Screen::start()?;
        loop {
            if screen.screen && !self.request.wide {
                theme.cols = terminal_size((theme.cols, 24)).0;
            }
            let (text, pace) = match self.frame(&theme) {
                Ok((text, _)) => {
                    wait = interval;
                    (text, format!("every {interval}s"))
                }
                // It will not appear by waiting.
                Err(error @ Error::Missing(_)) => return Err(error.into()),
                Err(error) => {
                    ct_sys::signals::check()?;
                    wait = backed_off(wait, interval);
                    (
                        said(&theme, &error),
                        theme.paint(
                            Role::Warn,
                            &format!("Slurm read failed, next try in {wait}s"),
                        ),
                    )
                }
            };
            let clock = time::local(time::seconds_now());
            let status = format!("{}:{:02}, {pace}", time::clock(clock), clock.second());
            if screen.show(&text, &status, pause(wait))? == Reader::Left {
                return Ok(OK);
            }
        }
    }
}

/// The wait after a failed read: twice the last one, never sooner than asked.
fn backed_off(wait: u64, interval: u64) -> u64 {
    interval.max((wait * 2).min(MAX_BACKOFF))
}

/// The time of a wait, whatever number --interval was given.
fn pause(wait: u64) -> Duration {
    Duration::from_secs(wait.min(LONGEST))
}

/// The clusters in the site's order (as every list has their servers), any it does not list after them by
/// name, wherever the command is run.
fn in_order(site: &Site, here: &str, served: Vec<String>) -> Vec<String> {
    let names: BTreeSet<String> = served.into_iter().chain([here.to_owned()]).collect();
    let listed = site
        .get("clusters")
        .items()
        .iter()
        .map(|cluster| cluster.get("name").text().to_owned());
    let listed: IndexSet<String> = listed.filter(|name| names.contains(name)).collect();
    listed
        .into_iter()
        .chain(names)
        .collect::<IndexSet<String>>()
        .into_iter()
        .collect()
}

/// The address of the Prometheus that watches a cluster, "" where the site names none.
fn prometheus_of(site: &Site, cluster: &str) -> String {
    if cluster.is_empty() {
        return site.get("prometheus_url").text().to_owned();
    }
    let mut listed = site.get("clusters").items().iter();
    listed
        .find(|listed| listed.get("name").text() == cluster)
        .map_or("", |listed| listed.get("prometheus_url").text())
        .to_owned()
}

fn read_live(url: &str) -> Live {
    if url.is_empty() {
        return Live::None;
    }
    live::read(url).map_or_else(|error| Live::Failed(error.to_string()), Live::Read)
}

fn said(theme: &Theme, error: &Error) -> String {
    theme.note(&[piece(error.to_string(), Role::Crit)], 2, 2) + "\n"
}

/// The sections a command line asks for, a blank line between them.
fn draw(theme: &Theme, model: &Model, request: &Request, order: &SiteOrder) -> String {
    let mut parts = Vec::new();
    parts.extend(
        request
            .list
            .as_ref()
            .map(|list| jobs::show(theme, model, list)),
    );
    if request.users {
        parts.push(users::show(theme, model, request.teams, order));
        parts.extend(if request.teams {
            let mine = model.users.iter().find(|user| user.name == model.me);
            let rows: Vec<_> = model.teams.rows.iter().collect();
            let mine = mine.map(|user| user.teams.as_slice()).unwrap_or_default();
            quota::show(theme, &model.teams.names, &rows, &model.teams.columns, mine)
        } else {
            None
        });
    }
    if request.why {
        parts.push(reasons::show(theme, model, request.detail));
    }
    parts.extend(
        request
            .resources
            .map(|asked| resources::show(theme, model, asked)),
    );
    if request.users || request.why || request.resources.is_some() {
        parts.extend(resources::privacy_note(theme, model));
    }
    parts.join("\n")
}

pub(crate) fn main(words: Vec<String>) -> ExitCode {
    let slurm = Slurm::from_env();
    run_main("sq", || {
        let site = Site::load();
        let (args, theme) = command().parse(&site, words)?;
        let request = Request::of(args);
        let interval = request.interval.filter(|_| !request.json);
        let mut session = Session {
            request,
            slurm,
            order: SiteOrder::of(&site),
            site,
            kept: BTreeMap::new(),
            clusters: None,
        };
        if session.request.json {
            return session.print_json();
        }
        if let Some(interval) = interval {
            return match session.watch(theme, interval) {
                // Ctrl-C is how a watch is ended.
                Err(Failure::Stopped { signal: 2 }) => Ok(OK),
                other => other,
            };
        }
        let (text, status) = session.frame(&theme)?;
        output::write(&text)?;
        Ok(status)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_wait_doubles_while_slurm_fails_and_is_capped() {
        let waits: Vec<u64> =
            std::iter::successors(Some(backed_off(2, 2)), |&wait| Some(backed_off(wait, 2)))
                .take(6)
                .collect();
        assert_eq!(waits, [4, 8, 16, 32, 60, 60]);
        assert_eq!(backed_off(90, 90), 90, "never sooner than asked");
    }

    #[test]
    fn the_longest_interval_is_a_time_the_clock_can_hold() {
        let largest = u64::try_from(i64::MAX).unwrap();
        for wait in [largest, backed_off(largest, largest)] {
            assert!(Instant::now().checked_add(pause(wait)).is_some());
        }
        assert_eq!(pause(5), Duration::from_secs(5));
    }
}
