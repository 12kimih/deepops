//! How often each program asks Slurm the same question, by watching for a while.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;
use std::sync::LazyLock;
use std::time::{Duration, Instant};

use ct_sys::exits::Failure;
use ct_sys::signals;
use regex::Regex;

use super::{HOPS, asks_slurm};
use crate::forbidden::Stat;
use crate::{fixed, host};

/// How long one sample watches, and how often it looks.
pub(super) const SECONDS: u64 = 10;
pub(super) const LENGTH: Duration = Duration::from_secs(SECONDS);
const STEP: Duration = Duration::from_millis(200);

/// An argument that only numbers one thing of many (a job's id, a time): a loop over the jobs
/// asks the same question of each.
static NUMBER: LazyLock<Regex> = LazyLock::new(|| fixed(r"^(-\w|[\w-]+=)?\d[\d_.,:T+-]*(\n?)$"));

/// What a client asks: its name and arguments, a number in them as any number; its name alone
/// once it is gone.
fn question(proc_root: &Path, pid: u32, comm: &str) -> String {
    let line = host::of(proc_root, pid, "cmdline").unwrap_or_default();
    let words = line.split('\0').skip(1).filter(|word| !word.is_empty());
    let words = words.map(|word| NUMBER.replace(word, "${1}#${2}").into_owned());
    std::iter::once(comm.to_owned())
        .chain(words)
        .collect::<Vec<_>>()
        .join(" ")
}

/// The process that asked, by "pid:start": the nearest ancestor of a client that was there
/// before the sample. Its shells come and go.
fn asker(
    proc_root: &Path,
    client: u32,
    parents: &HashMap<u32, u32>,
    there: &HashSet<u32>,
) -> Option<String> {
    let mut up = parents.get(&client).copied();
    for _ in 0..HOPS {
        match up {
            Some(pid) if pid != 0 && !there.contains(&pid) => up = parents.get(&pid).copied(),
            _ => break,
        }
    }
    let up = up.filter(|pid| *pid != 0)?;
    let stat = host::of(proc_root, up, "stat")?;
    Some(format!("{up}:{}", Stat::new(&stat)?.start()))
}

/// How often each program that was there before the sample asked the question it asked most,
/// itself or through children of its own. Only what started meanwhile is looked at: a process
/// takes the client's name when it runs it.
pub(super) fn take(proc_root: &Path) -> Result<BTreeMap<String, u64>, Failure> {
    let there: HashSet<u32> = host::pids(proc_root).into_iter().collect();
    let mut parents: HashMap<u32, u32> = HashMap::new();
    let mut clients: BTreeMap<u32, String> = BTreeMap::new();
    let until = Instant::now() + LENGTH;
    while Instant::now() < until {
        for pid in host::pids(proc_root) {
            if there.contains(&pid) || clients.contains_key(&pid) {
                continue;
            }
            let stat = host::of(proc_root, pid, "stat").unwrap_or_default();
            let Some(stat) = Stat::new(&stat) else {
                continue;
            };
            let parent = u32::try_from(stat.number(Stat::PARENT)).unwrap_or_default();
            parents.insert(pid, parent);
            if asks_slurm(&stat) {
                clients.insert(pid, question(proc_root, pid, stat.comm));
            }
        }
        signals::sleep(STEP)?;
    }
    let mut asked: BTreeMap<(String, String), u64> = BTreeMap::new();
    for (client, question) in clients {
        if let Some(asker) = asker(proc_root, client, &parents, &there) {
            *asked.entry((asker, question)).or_default() += 1;
        }
    }
    let mut most: BTreeMap<String, u64> = BTreeMap::new();
    for ((asker, _), count) in asked {
        let known = most.entry(asker).or_default();
        *known = (*known).max(count);
    }
    Ok(most)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_number_is_any_number() {
        let one = |word| NUMBER.replace(word, "${1}#${2}").into_owned();
        for (word, asked) in [
            ("12", "#"),
            ("-j12", "-j#"),
            ("--job=5_1", "--job=#"),
            ("12:30", "#"),
            ("u5x", "u5x"),
            ("-1", "-1"),
            ("5_[1]", "5_[1]"),
        ] {
            assert_eq!(one(word), asked);
        }
    }
}
