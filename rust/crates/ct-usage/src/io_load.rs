//! `usage io`: how hard a person loads the shared storage, and by what: their share of each
//! measured disk's time by the I/O rule's own measure, their jobs' and logins' I/O lately, and
//! what each node of theirs does now. All from Prometheus; nothing is measured here.

use std::collections::BTreeSet;
use std::process::ExitCode;

use ct_cli::{Command, Opt, Said, run_main};
use ct_prom::api::{At, Error, Prometheus, host_of, value};
use ct_site::Site;
use ct_slurm::hosts::hostnames;
use ct_slurm::read::Kind;
use ct_sys::exits::{CANNOT_RUN, Failure, Judges, UNKNOWN};
use ct_sys::output;
use ct_term::grid::{Column, Grid};
use ct_term::measure::size;
use ct_term::palette::Role;
use ct_term::theme::{Piece, Theme, piece};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{parse_int, truncate};
use indexmap::IndexMap;

use crate::io_report::{self, Judged, OVER_MINUTES, Report, percent, quoted};
use crate::usage::{Context, JSON_NOTE, Lines, Shown, table};

const NAME: &str = "usage io";

/// A cluster that measures no export has no share to show and no traffic to one.
fn note() -> Said {
    Said::from(
        "\
All from Prometheus (nothing is measured here):
",
    )
    .and_where(
        "io_share",
        "  disks   your share of each measured disk's time over the rule's window: each job
          of yours on every node (its node's disk time split by its jobs' syscall I/O, calls and bytes,
          or, on the measured basis, your own time from that node as the NFS server
          counted it, split among your jobs there), each login on the NFS server, and
          what the server counted from a node where you run no job (\"outside jobs\"),
          costed by the disk's measured model, I/Os as well as bytes (roles/prometheus
          rules io-usage.yml)
",
    )
    .and(
        "  I/O     roles/io_usage's counters: each job's reads and writes through system calls
          (page cache and pipes included: a ranking of your jobs, not their disk or NFS
          bytes) and each login's block I/O on the node's own disks, outside jobs
",
    )
    .and_where(
        "io_share",
        "  nodes   each node running a job of yours: what it reads from and writes to each
          measured export over the wire now (host_mount:nfs_*_bytes:rate5m), and that
          direction's share of the disk's time
",
    )
    .and(
        "\
The Grafana dashboard \"Storage by person\" (scripts/dashboards/storage_person.py)
draws the same I/O queries (io below) over time. Python 3.9 or newer, standard library only.",
    )
}

fn is_whole(text: &str) -> bool {
    parse_int(text).is_some()
}

pub fn command() -> Command {
    let options = vec![
        Opt::user("NAME", "someone else's figures instead of yours"),
        Opt::valued(&["--hours"], "N", "the I/O window, in hours (default 24)")
            .checked("int", is_whole)
            .brief(),
        Opt::valued(&["--top"], "N", "rows per table (default 10)").checked("int", is_whole),
        Opt::json("one object, schema 1 (below): jobs, logins, nodes, disks"),
    ];
    let summary = Said::default()
        .and_where("io_share", "your share of the shared storage's disk time, ")
        .and("your jobs' and logins' I/O")
        .and_where("io_share", ", whether the I/O rule counts you");
    Command {
        usage: "usage io [OPTIONS]".to_owned(),
        machine: Some("--json"),
        notes: vec![note(), JSON_NOTE.into()],
        summary_ko: Said::default()
            .and_where("io_share", "공유 스토리지 I/O 점유율, ")
            .and("내 잡과 로그인 노드 세션의 I/O")
            .and_where("io_share", ", 과다 점유 여부"),
        judges: Judges::Risk,
        ..Command::new(NAME, summary, options)
    }
}

/// The bytes a job or a login moved: by the host and the job's id or the login's disk.
struct Moved {
    host: String,
    of: String,
    read: f64,
    written: f64,
}

/// A source's share of a disk's time.
struct Shared {
    host: String,
    job: Option<String>,
    share: f64,
}

/// A person's part of a disk's time, by their sources.
struct Disk {
    mount: String,
    share: f64,
    jobs: Vec<Shared>,
    logins: Vec<Shared>,
    /// What the server measured from nodes they run no job on.
    outside: Vec<Shared>,
}

/// What a node does to an export over the wire now.
struct Node {
    host: String,
    mount: String,
    direction: &'static str,
    rate: f64,
    share: f64,
}

struct Load {
    hours: i64,
    minutes: i64,
    jobs: Vec<Moved>,
    logins: Vec<Moved>,
    nodes: Vec<Node>,
    /// None where no export is measured.
    disks: Option<Vec<Disk>>,
}

/// What is asked of a person's I/O.
struct Asked<'a> {
    prometheus: &'a Prometheus,
    user: &'a str,
    hours: i64,
    top: usize,
    mounts: &'a [String],
    /// The nodes their jobs run on.
    hosts: &'a BTreeSet<String>,
    minutes: i64,
    site: &'a Site,
}

impl Asked<'_> {
    fn series(
        &self,
        expression: &str,
        label: &str,
    ) -> Result<IndexMap<(String, String), f64>, Error> {
        let samples = self.prometheus.query(expression, At::Now)?;
        let each = samples.iter().filter_map(|sample| {
            let metric = sample.get("metric");
            let key = (
                host_of(metric).to_owned(),
                metric.get(label).text().to_owned(),
            );
            Some((key, value(sample)?))
        });
        Ok(each.collect())
    }

    /// The bytes of the person's jobs or logins over the window, those that moved the most first.
    fn moved(&self, who: &str, label: &str) -> Result<Vec<Moved>, Error> {
        let mut found: IndexMap<(String, String), (f64, f64)> = IndexMap::new();
        let (user, hours) = (quoted(self.user), self.hours);
        for direction in ["read", "written"] {
            let counter = format!("io_usage_{who}_{direction}_bytes_total");
            let expression =
                format!("sum by (host, {label}) (increase({counter}{{user={user}}}[{hours}h]))");
            for (key, bytes) in self.series(&expression, label)? {
                let (read, written) = found.entry(key).or_default();
                *(if direction == "read" { read } else { written }) = bytes;
            }
        }
        let mut moved: Vec<Moved> = found
            .into_iter()
            .map(|((host, of), (read, written))| Moved {
                host,
                of,
                read,
                written,
            })
            .filter(|moved| moved.read != 0.0 || moved.written != 0.0)
            .collect();
        moved.sort_by(|one, other| {
            let by_bytes = (other.read + other.written).total_cmp(&(one.read + one.written));
            by_bytes.then_with(|| {
                let place = |moved: &Moved| (self.site.host_key(&moved.host), moved.of.clone());
                place(one).cmp(&place(other))
            })
        });
        moved.truncate(self.top);
        Ok(moved)
    }

    fn nodes(&self, report: &Report) -> Result<Vec<Node>, Error> {
        let hosts: Vec<&str> = self.hosts.iter().map(String::as_str).collect();
        let hosts = quoted(&hosts.join("|"));
        let mut nodes = Vec::new();
        for (direction, moved) in [
            ("read", "host_mount:nfs_read_bytes:rate5m"),
            ("write", "host_mount:nfs_write_bytes:rate5m"),
        ] {
            let cost = format!(
                "host_mount_direction:nfs_disk_seconds:rate5m{{direction=\"{direction}\",host=~{hosts}}}"
            );
            let spent = self.series(&cost, "mountpoint")?;
            for (key, rate) in self.series(&format!("{moved}{{host=~{hosts}}}"), "mountpoint")? {
                let Some(state) = report.mounts.get(&key.1) else {
                    continue;
                };
                let share = spent.get(&key).copied().unwrap_or(0.0) / state.total.max(1.0);
                nodes.push(Node {
                    host: key.0,
                    mount: key.1,
                    direction,
                    rate,
                    share,
                });
            }
        }
        nodes.sort_by(|one, other| {
            let by_share = other.share.total_cmp(&one.share);
            by_share.then_with(|| {
                let place = |node: &Node| self.site.host_key(&node.host);
                place(one).cmp(&place(other))
            })
        });
        Ok(nodes)
    }

    fn collect(&self) -> Result<Load, Error> {
        let mut load = Load {
            hours: self.hours,
            minutes: self.minutes,
            jobs: self.moved("job", "job_id")?,
            logins: self.moved("login", "device")?,
            nodes: Vec::new(),
            disks: None,
        };
        if self.mounts.is_empty() {
            return Ok(load);
        }
        let report = Report::collect(
            self.prometheus,
            self.mounts,
            self.minutes,
            0,
            Some(self.user),
            self.site,
        )?;
        let disk = |person: &io_report::Person| {
            let scale = person.share / person.seconds;
            let by_host = |times: &[(String, f64)]| {
                let each = times.iter().map(|(host, seconds)| Shared {
                    host: host.clone(),
                    job: None,
                    share: seconds * scale,
                });
                each.collect()
            };
            let jobs = person.jobs.iter().map(|time| Shared {
                host: time.host.clone(),
                job: Some(time.job.clone()),
                share: time.seconds * scale,
            });
            Disk {
                mount: person.mount.clone(),
                share: person.share,
                jobs: jobs.collect(),
                logins: by_host(&person.logins),
                outside: by_host(&person.nodes),
            }
        };
        load.disks = Some(report.people.iter().map(disk).collect());
        if !self.hosts.is_empty() {
            load.nodes = self.nodes(&report)?;
        }
        Ok(load)
    }
}

fn list<T>(items: &[T], each: impl Fn(&T) -> Json) -> Json {
    Json::List(items.iter().map(each).collect())
}

impl Load {
    fn figures(&self) -> Map {
        let moved = |label: &'static str| {
            move |moved: &Moved| {
                object([
                    ("host", moved.host.as_str().into()),
                    (label, moved.of.as_str().into()),
                    ("read", moved.read.into()),
                    ("written", moved.written.into()),
                ])
            }
        };
        let shared = |shared: &Shared| {
            let mut fields = Map::new();
            fields.insert("host", shared.host.as_str().into());
            if let Some(job) = &shared.job {
                fields.insert("job_id", job.as_str().into());
            }
            fields.insert("share", shared.share.into());
            Json::Map(fields)
        };
        let node = |node: &Node| {
            object([
                ("host", node.host.as_str().into()),
                ("mount", node.mount.as_str().into()),
                ("direction", node.direction.into()),
                ("rate", node.rate.into()),
                ("share", node.share.into()),
            ])
        };
        let disk = |disk: &Disk| {
            object([
                ("mount", disk.mount.as_str().into()),
                ("share", disk.share.into()),
                ("jobs", list(&disk.jobs, shared)),
                ("logins", list(&disk.logins, shared)),
                ("outside", list(&disk.outside, shared)),
            ])
        };
        let mut figures = Map::new();
        figures.insert("hours", self.hours.into());
        figures.insert("minutes", self.minutes.into());
        figures.insert("jobs", list(&self.jobs, moved("job_id")));
        figures.insert("logins", list(&self.logins, moved("device")));
        figures.insert("nodes", list(&self.nodes, node));
        let disks = self
            .disks
            .as_ref()
            .map_or(Json::Null, |disks| list(disks, disk));
        figures.insert("disks", disks);
        figures
    }

    fn moved(&self, theme: &Theme, rows: &[Moved], [heading, title, counted]: [&str; 3]) -> String {
        let columns = vec![
            Column::left(heading).wrapping(),
            Column::left("HOST").wrapping(),
            Column::right("READ"),
            Column::right("WRITTEN"),
        ];
        let mut grid = Grid::new(theme, columns);
        for row in rows {
            grid.row(vec![
                vec![piece(&row.of, Role::Text)],
                vec![piece(&row.host, Role::Muted)],
                vec![piece(size(row.read), Role::Text)],
                vec![piece(size(row.written), Role::Text)],
            ]);
        }
        grid.render(
            title,
            &tally(format!("last {}h{counted}", self.hours), rows.is_empty()),
        )
    }

    fn disks(&self, theme: &Theme, disks: &[Disk], level: f64) -> String {
        let mut columns: Vec<Column> = ["DISK", "FROM", "HOST"]
            .map(|header| Column::left(header).wrapping())
            .into();
        columns.push(Column::right("SHARE"));
        let mut grid = Grid::new(theme, columns);
        for disk in disks {
            let role = if disk.share >= level {
                Role::Warn
            } else {
                Role::Text
            };
            grid.row(vec![
                vec![piece(&disk.mount, Role::Text)],
                vec![piece("all", Role::Muted)],
                vec![piece("", Role::Muted)],
                vec![piece(percent(disk.share), role)],
            ]);
            let sources = [
                (&disk.jobs, ""),
                (&disk.logins, "login"),
                (&disk.outside, "outside jobs"),
            ];
            for (shared, from) in sources {
                for one in shared {
                    let job = one.job.as_ref().map(|job| format!("job {job}"));
                    grid.row(vec![
                        vec![piece("", Role::Muted)],
                        vec![piece(job.unwrap_or_else(|| from.to_owned()), Role::Text)],
                        vec![piece(&one.host, Role::Muted)],
                        vec![piece(percent(one.share), Role::Text)],
                    ]);
                }
            }
        }
        let said = format!(
            "last {}m, the rule's level {}",
            self.minutes,
            percent(level)
        );
        let title = "Your share of the shared storage's disk time";
        grid.render(title, &tally(said, disks.is_empty()))
    }

    fn render(&self, theme: &Theme, level: f64) -> String {
        let mut tables = vec![
            self.moved(
                theme,
                &self.jobs,
                ["JOB", "I/O of jobs", ", reads from memory included"],
            ),
            self.moved(theme, &self.logins, ["DISK", "I/O of logins", ""]),
        ];
        if let Some(disks) = &self.disks {
            tables.push(self.disks(theme, disks, level));
        }
        if !self.nodes.is_empty() {
            let columns = vec![
                Column::left("NODE"),
                Column::left("EXPORT").wrapping(),
                Column::left("WAY"),
                Column::right("NOW"),
                Column::right("DISK TIME"),
            ];
            let mut grid = Grid::new(theme, columns);
            for node in &self.nodes {
                grid.row(vec![
                    vec![piece(&node.host, Role::Text)],
                    vec![piece(&node.mount, Role::Muted)],
                    vec![piece(node.direction, Role::Muted)],
                    vec![piece(format!("{}/s", size(node.rate)), Role::Text)],
                    vec![piece(percent(node.share), Role::Text)],
                ]);
            }
            let said = [piece("everyone's on them, now", Role::Sub)];
            tables.push(grid.render("Your nodes on the shared storage", &said));
        }
        tables.join("\n") + "\n"
    }
}

fn tally(said: String, is_empty: bool) -> Vec<Piece> {
    let mut pieces = vec![piece(said, Role::Sub)];
    if is_empty {
        pieces.push(piece("none", Role::Muted));
    }
    pieces
}

fn show(words: Vec<String>) -> Result<u8, Failure> {
    let site = Site::load();
    let (args, theme) = command().parse(&site, words)?;
    let number = |name, usual| args.text(name).map_or(Some(usual), parse_int).unwrap_or(0);
    let (hours, top) = (number("hours", 24), number("top", 10));
    if hours < 1 || top < 1 {
        output::say(&format!(
            "{NAME}: --hours and --top take a whole number from 1"
        ));
        return Ok(CANNOT_RUN);
    }
    let context = Context::of(site, args.text("user"), None)?;
    let Some(prometheus) = &context.prometheus else {
        output::say(&format!("{NAME}: no prometheus_url"));
        return Ok(UNKNOWN);
    };
    let asked = context.asked();
    let rule = asked.part("io").unwrap_or(&Json::Null);
    let jobs = context.slurm.load(Kind::Jobs)?;
    let mut hosts = BTreeSet::new();
    for job in jobs.records() {
        let flags = job.get("job_state").items();
        if job.get("user_name").text() == context.user
            && flags.iter().any(|flag| flag.text() == "RUNNING")
        {
            hosts.extend(hostnames(job.get("nodes").text()));
        }
    }
    let mounts = rule
        .get("mounts")
        .items()
        .iter()
        .map(|mount| mount.text().to_owned());
    let minutes = rule.get("minutes").as_float().map_or(0, truncate);
    let load = Asked {
        prometheus,
        user: &context.user,
        hours,
        top: usize::try_from(top).unwrap_or(usize::MAX),
        mounts: &mounts.collect::<Vec<_>>(),
        hosts: &hosts,
        minutes: if minutes == 0 { OVER_MINUTES } else { minutes },
        site: &context.site,
    };
    let load = load.collect()?;
    let rows = [io_report::measure(&asked)?];
    let level = Judged::read(prometheus)?.map_or(1.0, |judged| judged.share);
    let shown = Shown {
        command: NAME,
        user: &context.user,
        rows: &rows,
        figures: load.figures(),
    };
    shown.emit(args.on("json"), || {
        let what = if rule.get("mounts").truthy() {
            "Shared storage load"
        } else {
            "I/O"
        };
        let title = format!("{what} of {}", context.user);
        table(&rows, &theme, &title, Lines::Every) + &load.render(&theme, level)
    })
}

pub fn main(words: Vec<String>) -> ExitCode {
    run_main(NAME, || show(words))
}
