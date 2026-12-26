//! gres-topology: whether a node's gres.conf lines give each GPU the cores of its own socket.
//!
//! A line whose Cores are not its GPUs' socket's binds jobs across the socket link, and nothing
//! says so; a GPU that comes back under another device minor after a reboot moves the same way.
//! Each GPU is measured from the kernel alone: its minor from the driver, its socket from the
//! CPUs local to its PCI device. Slurm numbers cores the way hwloc orders them: socket by
//! socket, within one by the first CPU of each core.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::io::{self, Read as _};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use ct_cli::plain::{Arg, Parser};
use ct_cli::run_main;
use ct_slurm::gres_conf::{self, Line, node_lines};
use ct_sys::exits::{AT_RISK, CANNOT_RUN, Failure, OK};
use ct_sys::output;
use ct_text::json::{Style, dumps};
use ct_text::text::{all_digits, of_file as text_of, partition, strip};
use indexmap::IndexMap;

use crate::cpu_list::shortest;
use crate::said::{integer, of_file};

const NAME: &str = "gres-topology";
pub(crate) const SLURM_DIR: &str = "/etc/slurm";
const CPUS: &str = "/sys/devices/system/cpu";
const DEVICES: &str = "/sys/bus/pci/devices";
const GPUS: &str = "/proc/driver/nvidia/gpus";

fn parser() -> Parser {
    let check = Parser::new(
        "",
        "",
        vec![
            Arg::option(&["--conf"]).help("default: beside the slurm.conf Slurm reads"),
            Arg::option(&["--slurm-dir"]).default(SLURM_DIR),
            Arg::option(&["--node"]),
        ],
    );
    let lines = Parser::new("", "", vec![Arg::option(&["--type"]).named("gres_type")]);
    let about = "gres_topology: whether a node's gres.conf lines give each GPU the cores of its own socket.";
    Parser::new(NAME, about, Vec::new())
        .subcommands("action", vec![("check", "", check), ("lines", "", lines)])
}

pub(crate) fn main(words: &[String]) -> ExitCode {
    run_main(NAME, || {
        let given = parser().parse(words)?;
        let refused = |why: String| {
            output::say(&format!("{NAME}: {why}"));
            Failure::Exit(CANNOT_RUN)
        };
        let sockets = Sockets::measured().map_err(refused)?;
        let gpus = gpus(&sockets).map_err(refused)?;
        if given.text("action") == Some("lines") {
            let kind = given.text("gres_type").filter(|kind| !kind.is_empty());
            for line in measured_lines(&gpus, &sockets, kind) {
                output::write(&format!("  - {{{line}}}\n"))?;
            }
            return Ok(OK);
        }
        let node = given.text("node").map_or_else(own_name, str::to_owned);
        let text = match given.text("conf").filter(|path| !path.is_empty()) {
            Some("-") => standard_input(),
            Some(path) => read(Path::new(path)),
            None => {
                let directory = given.text("slurm_dir").unwrap_or(SLURM_DIR);
                read(&gres_conf::path(Path::new(directory)))
            }
        };
        let (lines, autodetect) = node_lines(&text.map_err(refused)?, &node);
        let problems = judge(&lines, &gpus, &sockets, autodetect != "off");
        if problems.is_empty() {
            return Ok(OK);
        }
        output::write(&format!(
            "gres.conf Cores differ from the GPUs' sockets: {}\n",
            problems.join("; ")
        ))?;
        Ok(AT_RISK)
    })
}

/// This host's name without its domain.
fn own_name() -> String {
    let name = nix::unistd::gethostname().unwrap_or_default();
    let name = name.to_string_lossy();
    partition(&name, ".").0.to_owned()
}

fn standard_input() -> Result<String, String> {
    let mut bytes = Vec::new();
    let read = io::stdin().read_to_end(&mut bytes);
    read.map_err(|error| error.to_string())?;
    text_of(bytes).map_err(|error| error.to_string())
}

fn read(path: &Path) -> Result<String, String> {
    let bytes = fs::read(path).map_err(|error| of_file(path, &error))?;
    text_of(bytes).map_err(|error| error.to_string())
}

/// The numbers of a list such as "0-3,8,10-11", each as often as it stands there.
fn ranges(text: &str) -> Result<Vec<i64>, String> {
    let mut found = Vec::new();
    for part in text.split(',').map(strip).filter(|part| !part.is_empty()) {
        let (first, last) = partition(part, "-");
        let last = integer(if last.is_empty() { first } else { last });
        found.extend(integer(first)?..=last?);
    }
    Ok(found)
}

/// The host's sockets, by the rank of their package number.
struct Sockets {
    /// Slurm's numbers of each socket's cores.
    cores: BTreeMap<usize, Vec<i64>>,
    of_cpu: HashMap<i64, usize>,
}

impl Sockets {
    fn measured() -> Result<Self, String> {
        let base = Path::new(CPUS);
        let failed = |error: io::Error| of_file(base, &error);
        let mut packages: Vec<(i64, i64)> = Vec::new();
        let mut cores = BTreeSet::new();
        for entry in fs::read_dir(base).map_err(failed)? {
            let entry = entry.map_err(failed)?;
            let name = entry.file_name().to_string_lossy().into_owned();
            let topology = entry.path().join("topology");
            let Some(number) = name.strip_prefix("cpu").filter(|number| all_digits(number)) else {
                continue;
            };
            if !topology.is_dir() {
                continue; // offline
            }
            let package = integer(strip(&read(&topology.join("physical_package_id"))?))?;
            packages.push((integer(number)?, package));
            let siblings = ranges(&read(&topology.join("thread_siblings_list"))?)?;
            let first = siblings.into_iter().min();
            cores.insert((package, first.ok_or("min() arg is an empty sequence")?));
        }
        let ranked: BTreeSet<i64> = packages.iter().map(|&(_, package)| package).collect();
        let rank = |package: i64| ranked.range(..package).count();
        let mut found = Sockets {
            cores: BTreeMap::new(),
            of_cpu: packages
                .iter()
                .map(|&(cpu, package)| (cpu, rank(package)))
                .collect(),
        };
        for ((package, _), number) in cores.into_iter().zip(0..) {
            found.cores.entry(rank(package)).or_default().push(number);
        }
        Ok(found)
    }

    fn list(&self, socket: usize) -> String {
        shortest(self.cores.get(&socket).into_iter().flatten().copied())
    }
}

/// The device file of every GPU the driver shows, with its socket; None for one near the CPUs of
/// several, or of none. Nothing where no driver is loaded.
type Gpus = IndexMap<String, Option<usize>>;

fn gpus(sockets: &Sockets) -> Result<Gpus, String> {
    let top = Path::new(GPUS);
    if !top.is_dir() {
        return Ok(Gpus::new());
    }
    let entries = fs::read_dir(top).map_err(|error| of_file(top, &error))?;
    let mut buses: Vec<PathBuf> = entries
        .map_while(Result::ok)
        .map(|entry| entry.path())
        .collect();
    buses.sort();
    let mut found = Gpus::new();
    for path in buses {
        let about = read(&path.join("information"))?;
        let bus = path.file_name().unwrap_or_default().to_string_lossy();
        let device = Path::new(DEVICES).join(bus.to_lowercase());
        let local = ranges(&read(&device.join("local_cpulist"))?)?;
        let near: BTreeSet<usize> = local
            .iter()
            .filter_map(|cpu| sockets.of_cpu.get(cpu).copied())
            .collect();
        if let Some(minor) = device_minor(&about) {
            let only = near.first().copied().filter(|_| near.len() == 1);
            found.insert(format!("/dev/nvidia{minor}"), only);
        }
    }
    Ok(found)
}

/// The digits of a GPU's "Device Minor:" line.
fn device_minor(about: &str) -> Option<&str> {
    about.split('\n').find_map(|line| {
        let rest = line.strip_prefix("Device Minor:")?;
        let rest = ct_text::text::lstrip(rest);
        let end = rest
            .find(|c| ct_text::chars::decimal(c).is_none())
            .unwrap_or(rest.len());
        rest.get(..end).filter(|digits| !digits.is_empty())
    })
}

/// What is wrong with the lines. Under `AutoDetect` a line without Cores is Slurm's to complete:
/// it takes each device's from the detection, and only checks the ones that are given.
fn judge(lines: &[Line], gpus: &Gpus, sockets: &Sockets, detected: bool) -> Vec<String> {
    let mut problems = Vec::new();
    for line in lines {
        let gpu = line.get("Name").is_none_or(|name| name == "gpu");
        let (Some(file), cores) = (line.get("File").filter(|_| gpu), line.get("Cores")) else {
            continue;
        };
        if detected && cores.is_none() {
            continue;
        }
        let problem = problem(file, cores.map(String::as_str), gpus, sockets);
        problems.extend(problem.unwrap_or_else(|_no_list| {
            let cores = cores.map_or("none", String::as_str);
            Some(format!("File={file} Cores={cores}: not lists of numbers"))
        }));
    }
    problems
}

/// What is wrong with a line of these files and cores; an error where one of them is no list.
fn problem(
    file: &str,
    cores: Option<&str>,
    gpus: &Gpus,
    sockets: &Sockets,
) -> Result<Option<String>, String> {
    let named = device_files(file)?;
    // One the driver does not show is the count of GPUs' to judge.
    let seen: Vec<Option<usize>> = named
        .iter()
        .filter_map(|file| gpus.get(file).copied())
        .collect();
    let Some(first) = seen.first() else {
        return Ok(None);
    };
    let Some(socket) = first.filter(|_| seen.iter().all(|socket| socket == first)) else {
        return Ok(Some(format!("File={file}: its GPUs are not on one socket")));
    };
    let want = sockets.list(socket);
    let have = cores.map_or(Ok(String::new()), |cores| ranges(cores).map(shortest))?;
    let shown = if have.is_empty() { "none" } else { &have };
    Ok((have != want).then(|| format!("File={file} Cores={shown}: its socket's cores are {want}")))
}

/// The device files of a line's File: /dev/nvidia0, /dev/nvidia[0-3,5].
fn device_files(text: &str) -> Result<Vec<String>, String> {
    let mut found = Vec::new();
    for path in outside_brackets(text).into_iter().map(strip) {
        // The first bracket with a list in it.
        let listed = path.match_indices('[').find_map(|(at, _)| {
            let (head, rest) = path.split_at(at);
            let (list, tail) = rest.strip_prefix('[')?.split_once(']')?;
            let plain = |c: char| c.is_ascii_digit() || c == ',' || c == '-';
            (!list.is_empty() && list.chars().all(plain)).then_some((head, list, tail))
        });
        match listed {
            Some((head, list, tail)) => {
                found.extend(ranges(list)?.iter().map(|n| format!("{head}{n}{tail}")));
            }
            None if path.is_empty() => {}
            None => found.push(path.to_owned()),
        }
    }
    Ok(found)
}

/// The parts of a text between its commas; one inside brackets, where the next bracket closes,
/// parts nothing.
fn outside_brackets(text: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut start = 0;
    for (at, _) in text.match_indices(',') {
        let rest = text.get(at + 1..).unwrap_or_default();
        let closes = rest.find(['[', ']']);
        if closes.is_some_and(|place| rest.get(place..).is_some_and(|rest| rest.starts_with(']'))) {
            continue;
        }
        found.push(text.get(start..at).unwrap_or_default());
        start = at + 1;
    }
    found.push(text.get(start..).unwrap_or_default());
    found
}

/// The lines the GPUs measure to, one for each socket that has any, as `slurm_gres` YAML.
fn measured_lines(gpus: &Gpus, sockets: &Sockets, kind: Option<&str>) -> Vec<String> {
    let mut by_socket: BTreeMap<usize, Vec<i64>> = BTreeMap::new();
    for (file, socket) in gpus {
        let minor = file.strip_prefix("/dev/nvidia").map(integer);
        if let (Some(socket), Some(Ok(minor))) = (socket, minor) {
            by_socket.entry(*socket).or_default().push(minor);
        }
    }
    let line = |(socket, minors): (usize, Vec<i64>)| {
        let minors = shortest(minors);
        let file = if all_digits(&minors) {
            format!("/dev/nvidia{minors}")
        } else {
            format!("/dev/nvidia[{minors}]")
        };
        let kind = kind.map_or_else(String::new, |kind| format!(", Type: {kind}"));
        let file = dumps(&file.into(), Style::default());
        format!(
            "Name: gpu{kind}, File: {file}, Cores: {}",
            sockets.list(socket)
        )
    };
    by_socket.into_iter().map(line).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn files_are_read_with_their_brackets() {
        let of = |text| device_files(text).unwrap();
        assert_eq!(
            of("/dev/a[0-1,3],/dev/b"),
            ["/dev/a0", "/dev/a1", "/dev/a3", "/dev/b"]
        );
        assert_eq!(of("/dev/a[x], /dev/b,"), ["/dev/a[x]", "/dev/b"]);
        assert!(device_files("/dev/a[-]").is_err());
    }

    #[test]
    fn a_minor_is_a_line_of_its_own() {
        assert_eq!(
            device_minor("Model: X\nDevice Minor: \t 5\nDevice Minor: 6"),
            Some("5")
        );
        assert_eq!(device_minor("xDevice Minor: 5"), None);
    }
}
