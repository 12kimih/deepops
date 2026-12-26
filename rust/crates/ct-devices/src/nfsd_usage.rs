//! nfsd-usage: what this NFS server does for each client and person, by export, measured in nfsd
//! itself.
//!
//! The role's bpftrace program counts in the kernel, by client address, uid and the device of
//! the file served; the uid is the one the client sent, before any squashing. The totals start
//! from 0 whenever the program starts, which is a counter's reset to Prometheus. When it stops
//! the textfile goes: no series is better than a frozen one, which would read as nobody doing
//! anything.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::ErrorKind;
use std::net::Ipv4Addr;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::run_main;
use ct_prom::textfile::line as series;
use ct_site::config::{Keys, Kind, require};
use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::{files, output, signals, time};
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object};
use ct_text::number::{float, general};
use ct_text::text::words as split_words;
use indexmap::{IndexMap, IndexSet};

use crate::accounts::Logins;
use crate::probe::{Asked, Probe, STALL, device, map_row};
use crate::said::unforeseen;

const NAME: &str = "nfsd-usage";
const USAGE: &str = "    nfsd-usage CONFIG.json            run the probe, write the textfile every print, until stopped
    nfsd-usage CONFIG.json --once N   run it N seconds and print the parsed totals as JSON";

/// A map of the program's, and the series it becomes.
struct Counter {
    map: &'static str,
    series: &'static str,
    help: &'static str,
    /// What one of the map's units is in the series' own.
    scale: f64,
}

const fn counter(map: &'static str, series: &'static str, help: &'static str) -> Counter {
    Counter {
        map,
        series,
        help,
        scale: 1.0,
    }
}

/// In the order the program prints them.
const COUNTERS: [Counter; 7] = [
    counter(
        "requests",
        "nfsd_usage_requests_total",
        "NFS requests nfsd answered.",
    ),
    Counter {
        scale: 1e-9,
        ..counter(
            "service_ns",
            "nfsd_usage_service_seconds_total",
            "Time nfsd threads spent on the requests.",
        )
    },
    counter(
        "read_bytes",
        "nfsd_usage_read_bytes_total",
        "Bytes nfsd read for READ operations.",
    ),
    counter(
        "reads",
        "nfsd_usage_reads_total",
        "READ operations nfsd served.",
    ),
    counter(
        "written_bytes",
        "nfsd_usage_written_bytes_total",
        "Bytes nfsd wrote for WRITE operations.",
    ),
    counter(
        "writes",
        "nfsd_usage_writes_total",
        "WRITE operations nfsd served.",
    ),
    counter(
        "commits",
        "nfsd_usage_commits_total",
        "COMMIT operations nfsd served.",
    ),
];

pub(crate) fn main(words: &[String]) -> ExitCode {
    let Some(asked) = Asked::read(words) else {
        output::say(USAGE);
        return ExitCode::from(CANNOT_RUN);
    };
    run_main(NAME, || {
        let done = match asked {
            Asked::Daemon(path) => watch(&Config::load(path)?),
            Asked::Once(path, seconds) => once(&Config::load(path)?, seconds),
        };
        match done {
            // The service manager's stop is an end like any other.
            Err(Failure::Stopped { signal: 15 }) => Ok(OK),
            done => done.map_err(|failure| unforeseen(NAME, failure)),
        }
    })
}

struct Config {
    bpftrace: String,
    program: String,
    textfile: String,
    /// The inventory's host of each client address.
    clients: IndexMap<String, String>,
    /// The mounts whose exports are measured.
    mounts: IndexSet<String>,
    mountinfo: String,
    stall_seconds: i64,
}

impl Config {
    fn load(path: &str) -> Result<Self, Failure> {
        let config = require(
            path,
            Keys {
                needed: &[
                    ("bpftrace", Kind::Text),
                    ("program", Kind::Text),
                    ("textfile", Kind::Text),
                    ("clients", Kind::Map),
                    ("mounts", Kind::List),
                ],
                optional: &[("stall_seconds", Kind::Whole), ("mountinfo", Kind::Text)],
                retired: &[],
            },
        )?;
        let config = Json::Map(config);
        let wrong = |what: &str| Failure::CannotRun(format!("{path}: {what}"));
        let mounts = config.get("mounts").items().iter().map(|mount| {
            let path = mount.as_str().filter(|path| path.starts_with('/'));
            path.map(str::to_owned)
        });
        let mounts: Option<IndexSet<String>> = mounts.collect();
        let mounts = mounts.ok_or_else(|| wrong("mounts are the measured mounts' paths"))?;
        let clients = config.get("clients").as_map().into_iter().flatten();
        let clients: Option<IndexMap<String, String>> = clients
            .map(|(address, host)| {
                let host = host.as_str().filter(|host| !host.is_empty())?;
                Some((address.to_owned(), host.to_owned()))
            })
            .collect();
        let text = |key| config.get(key).text().to_owned();
        Ok(Config {
            bpftrace: text("bpftrace"),
            program: text("program"),
            textfile: text("textfile"),
            clients: clients.ok_or_else(|| wrong("clients maps each address to a host name"))?,
            mounts,
            mountinfo: config
                .get("mountinfo")
                .as_str()
                .unwrap_or("/proc/self/mountinfo")
                .to_owned(),
            stall_seconds: config.get("stall_seconds").as_int().unwrap_or(STALL),
        })
    }

    /// The mount of each device number, of the measured mounts that are mounts here.
    fn devices(&self) -> IndexMap<String, String> {
        // Without a mount table no file is on a measured mount.
        let text = fs::read_to_string(&self.mountinfo).unwrap_or_default();
        let mut found = IndexMap::new();
        for line in text.split('\n') {
            // BUG(port): a space in a mount's path stands there as \040 and is not undone.
            if let [_, _, number, _, point, ..] = split_words(line).as_slice()
                && self.mounts.contains(*point)
            {
                found.insert((*number).to_owned(), (*point).to_owned());
            }
        }
        found
    }

    fn probe(&self) -> Result<Probe, Failure> {
        signals::catch_terminate().map_err(|error| Failure::File { path: None, error })?;
        Probe::start(NAME, &self.bpftrace, &[&self.program], self.stall_seconds)
    }
}

/// Whose a figure is.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
struct Owner {
    client_host: String,
    user: String,
    /// "" for a file on any other filesystem, and for a request that touched none.
    mountpoint: String,
}

/// The totals of one print, by the labels the series carry.
#[derive(Debug, Default)]
struct Totals {
    /// Of each map, in the order they were printed.
    counts: IndexMap<String, BTreeMap<Owner, i64>>,
    /// The addresses no inventory host has.
    unknown: BTreeSet<String>,
}

impl Totals {
    fn of(
        print: &[String],
        config: &Config,
        devices: &IndexMap<String, String>,
        logins: &mut Logins,
    ) -> Self {
        // A key printed twice is its later value.
        let mut maps: IndexMap<&str, IndexMap<[i64; 3], i64>> = IndexMap::new();
        for row in print.iter().filter_map(|line| map_row(line)) {
            let known = COUNTERS.iter().any(|counter| counter.map == row.map);
            if let (true, Ok(key)) = (known, <[i64; 3]>::try_from(row.key)) {
                maps.entry(row.map).or_default().insert(key, row.value);
            }
        }
        let mut totals = Totals::default();
        for (map, rows) in maps {
            let counts = totals.counts.entry(map.to_owned()).or_default();
            for ([client, uid, number], value) in rows {
                let address = address(client);
                let client_host = config.clients.get(&address).cloned().unwrap_or_else(|| {
                    totals.unknown.insert(address.clone());
                    if address.is_empty() {
                        "unknown".to_owned()
                    } else {
                        address
                    }
                });
                let owner = Owner {
                    client_host,
                    user: logins.of(uid),
                    mountpoint: devices.get(&device(number)).cloned().unwrap_or_default(),
                };
                let count = counts.entry(owner).or_insert(0);
                *count = count.saturating_add(value);
            }
        }
        totals
    }

    fn text(&self) -> String {
        let mut out = Vec::new();
        for counter in &COUNTERS {
            let name = counter.series;
            out.push(format!("# HELP {name} {}", counter.help));
            out.push(format!("# TYPE {name} counter"));
            for (owner, &count) in self.counts.get(counter.map).into_iter().flatten() {
                let labels = [
                    ("client_host", &owner.client_host),
                    ("user", &owner.user),
                    ("mountpoint", &owner.mountpoint),
                ];
                let value = general(float(count) * counter.scale, 9);
                out.push(series(name, &labels, &value));
            }
        }
        for (name, help, value) in [
            (
                "nfsd_usage_unknown_clients",
                "Client addresses no inventory host has.",
                i64::try_from(self.unknown.len()).unwrap_or(i64::MAX),
            ),
            ("nfsd_usage_up", "Whether the nfsd probe prints.", 1),
            (
                "nfsd_usage_last_success_timestamp_seconds",
                "When nfsd-usage last wrote its counts.",
                time::seconds_now(),
            ),
        ] {
            out.push(format!(
                "# HELP {name} {help}\n# TYPE {name} gauge\n{name} {value}"
            ));
        }
        out.join("\n") + "\n"
    }

    fn json(&self, devices: &IndexMap<String, String>) -> Json {
        let text = |text: &String| Json::from(text.as_str());
        let of = |(owner, value): (&Owner, &i64)| {
            object([
                ("client_host", text(&owner.client_host)),
                ("user", text(&owner.user)),
                ("mountpoint", text(&owner.mountpoint)),
                ("value", (*value).into()),
            ])
        };
        let counts = self.counts.iter().map(|(map, counts)| {
            let rows = counts.iter().map(of).collect();
            (map.as_str(), Json::List(rows))
        });
        let devices = devices
            .iter()
            .map(|(number, mount)| (number.as_str(), text(mount)));
        object([
            ("devices", Json::Map(devices.collect::<Map>())),
            (
                "unknown_clients",
                Json::List(self.unknown.iter().map(text).collect()),
            ),
            ("totals", Json::Map(counts.collect::<Map>())),
        ])
    }
}

/// The IPv4 address of the program's key, whose bytes stand in memory order; "" for 0, which is
/// no IPv4.
fn address(key: i64) -> String {
    match u32::try_from(key) {
        Ok(0) | Err(_) => String::new(),
        Ok(key) => Ipv4Addr::from(key.to_le_bytes()).to_string(),
    }
}

/// Writes the counts at every print until the program ends or this is stopped.
fn watch(config: &Config) -> Result<u8, Failure> {
    let done = write_each(config);
    match fs::remove_file(&config.textfile) {
        Err(error) if error.kind() != ErrorKind::NotFound => {
            return Err(Failure::file(&config.textfile, error));
        }
        _ => {}
    }
    Err(done)
}

/// Never ends but by a failure.
fn write_each(config: &Config) -> Failure {
    let each = || -> Result<(), Failure> {
        let devices = config.devices();
        let mut logins = Logins::default();
        let mut probe = config.probe()?;
        loop {
            let print = probe.next_print()?;
            let totals = Totals::of(&print, config, &devices, &mut logins);
            files::write_textfile(Path::new(&config.textfile), &totals.text(), None)?;
        }
    };
    each().err().unwrap_or(Failure::Closed)
}

/// Prints the totals after so many seconds, as JSON.
fn once(config: &Config, seconds: i64) -> Result<u8, Failure> {
    let devices = config.devices();
    let mut logins = Logins::default();
    let started = time::now();
    let mut probe = config.probe()?;
    let totals = loop {
        let print = probe.next_print()?;
        let totals = Totals::of(&print, config, &devices, &mut logins);
        if time::now() - started >= float(seconds) {
            break totals;
        }
    };
    drop(probe);
    let style = Style {
        indent: Some(1),
        ..Style::default()
    };
    output::write(&(dumps(&totals.json(&devices), style) + "\n"))?;
    Ok(OK)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_address_is_read_in_memory_order() {
        assert_eq!(
            address(i64::from(u32::from_le_bytes([192, 0, 2, 1]))),
            "192.0.2.1"
        );
        assert_eq!(address(0), "");
    }
}
