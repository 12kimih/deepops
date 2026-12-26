//! The accounting database, through its own clients: dumped, loaded elsewhere and counted.

use std::fs::File;
use std::path::Path;
use std::thread;
use std::time::{Duration, Instant};

use ct_sys::proc::{Call, How};
use ct_sys::signals;
use ct_text::number::parse_int;
use ct_text::text::{lines, repr, strip, words};
use indexmap::IndexMap;

use crate::sets::Error;

/// How long a dump waits for a server that is catching up, and between two looks.
const READY_WAIT: Duration = Duration::from_mins(20);
const READY_EVERY: Duration = Duration::from_secs(10);
/// What this host's server does here stays its own: in a Galera cluster every host tests its own
/// copy, and a scratch database replicated would meet the others'.
const LOCAL: &str = "--init-command=SET SESSION wsrep_on=OFF";

/// The host's server, each of its answers within a time.
pub(super) struct Database {
    pub(super) time: Duration,
}

impl Database {
    fn ask(&self, sql: &str, database: Option<&str>) -> Result<String, Error> {
        let argv = ["mariadb", LOCAL, "--batch", "--skip-column-names"]
            .into_iter()
            .chain(database)
            .chain(["-e", sql]);
        Ok(Call::new(argv, self.time).check()?.text().stdout)
    }

    /// Waits until the server here answers queries: at once for a lone one, once it caught up
    /// for one of a Galera cluster.
    pub(super) fn wait_until_ready(&self) -> Result<(), Error> {
        let began = Instant::now();
        ready(|sql| self.ask(sql, None), thread::sleep, || began.elapsed())
    }

    /// One consistent snapshot, compressed as it streams: no uncompressed copy on the disk.
    pub(super) fn dump(&self, database: &str, into: &Path) -> Result<(), Error> {
        let argv = [
            "bash",
            "-o",
            "pipefail",
            "-c",
            "\"$@\" | gzip -c",
            "bash",
            "mariadb-dump",
            "--single-transaction",
            "--quick",
            "--routines",
            "--triggers",
            "--events",
            database,
        ];
        let file = File::create(into).map_err(|error| Error::file(into, error))?;
        match Call::new(argv, self.time).output_file(file).check() {
            Ok(_) => Ok(()),
            Err(failed) => Err(match &failed.how {
                How::Ended(raw) => Error::Said(format!("mariadb-dump failed ({})", raw.status)),
                _ => failed.into(),
            }),
        }
    }

    /// Loads a dump into a scratch database and compares its tables with the live one's; what is
    /// wrong with it. The scratch database goes whatever happens.
    pub(super) fn compared(
        &self,
        dump: &Path,
        live: &str,
        scratch: &str,
    ) -> Result<Vec<String>, Error> {
        let drop = format!("DROP DATABASE IF EXISTS `{scratch}`");
        self.ask(&format!("{drop}; CREATE DATABASE `{scratch}`"), None)?;
        let found = self.load(dump, scratch).and_then(|()| {
            let (live, restored) = (self.counts(live)?, self.counts(scratch)?);
            Ok(differences(&live, &restored))
        });
        // Ctrl-C ends the comparison, not before the scratch database is gone.
        let stopped = signals::take();
        self.ask(&drop, None)?;
        stopped.map_or(found, |stopped| Err(stopped.into()))
    }

    fn load(&self, dump: &Path, scratch: &str) -> Result<(), Error> {
        let load = "gzip -dc | \"$@\"";
        let argv = [
            "bash", "-o", "pipefail", "-c", load, "bash", "mariadb", LOCAL, scratch,
        ];
        let dump = File::open(dump).map_err(|error| Error::file(dump, error))?;
        Call::new(argv, self.time)
            .inherit()
            .input_file(dump)
            .check()?;
        Ok(())
    }

    /// The rows of each table of a database.
    fn counts(&self, database: &str) -> Result<IndexMap<String, i64>, Error> {
        let tables = self.ask(
            &format!(
                "SELECT table_name, table_rows FROM information_schema.tables \
                 WHERE table_schema = '{database}' AND table_type = 'BASE TABLE'"
            ),
            None,
        )?;
        lines(&tables)
            .into_iter()
            .map(|line| {
                let row: Vec<&str> = line.split('\t').collect();
                let [name, rows] = row.as_slice() else {
                    return Err(Error::Said(if row.len() < 2 {
                        format!(
                            "not enough values to unpack (expected 2, got {})",
                            row.len()
                        )
                    } else {
                        "too many values to unpack (expected 2)".to_owned()
                    }));
                };
                let count = if *rows == "NULL" {
                    0
                } else {
                    let said =
                        self.ask(&format!("SELECT COUNT(*) FROM `{name}`"), Some(database))?;
                    count(strip(&said))?
                };
                Ok(((*name).to_owned(), count))
            })
            .collect()
    }
}

fn count(said: &str) -> Result<i64, Error> {
    if said.is_empty() {
        return Ok(0);
    }
    parse_int(said).ok_or_else(|| {
        Error::Said(format!(
            "invalid literal for int() with base 10: {}",
            repr(said)
        ))
    })
}

/// What a restored database lacks of the live one.
fn differences(live: &IndexMap<String, i64>, restored: &IndexMap<String, i64>) -> Vec<String> {
    live.iter()
        .filter_map(|(table, &rows)| match restored.get(table) {
            None => Some(format!("table {table} missing from the backup")),
            Some(&found) if found > rows => Some(format!(
                "table {table}: backup has more rows ({found}) than live ({rows})"
            )),
            Some(0) if rows != 0 => Some(format!(
                "table {table}: empty in the backup, {rows} rows live"
            )),
            Some(_) => None,
        })
        .collect()
}

/// Asks a server until it is in step with its cluster. Whether it is of one, the setting
/// `wsrep_on` says: a lone server of 12.3 has every wsrep status all the same, `wsrep_ready` OFF
/// among them, and its backups waited for a cluster.
fn ready(
    mut ask: impl FnMut(&str) -> Result<String, Error>,
    mut sleep: impl FnMut(Duration),
    mut waited: impl FnMut() -> Duration,
) -> Result<(), Error> {
    if !words(&ask("SHOW GLOBAL VARIABLES LIKE 'wsrep_on'")?).contains(&"ON") {
        return Ok(());
    }
    loop {
        let said = ask("SHOW GLOBAL STATUS LIKE 'wsrep%'")?;
        let status = |key: &str| {
            lines(&said)
                .into_iter()
                .filter_map(|line| line.split_once('\t'))
                .rfind(|(name, _)| *name == key)
                .map(|(_, value)| value.to_owned())
        };
        if status("wsrep_ready").is_none_or(|ready| ready == "ON") {
            return Ok(());
        }
        if waited() >= READY_WAIT {
            let shown = |key: &str| status(key).unwrap_or_else(|| "None".to_owned());
            return Err(Error::Said(format!(
                "the database server here is not in step with the cluster's others \
                 (wsrep_cluster_status {}, {})",
                shown("wsrep_cluster_status"),
                shown("wsrep_local_state_comment")
            )));
        }
        sleep(READY_EVERY);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WAITING: &str = "wsrep_cluster_status\tnon-Primary\nwsrep_local_state_comment\tInitialized\nwsrep_ready\tOFF\n";

    /// A server that gives these answers in turn, the last for ever; how often it was waited for.
    fn waits(answers: &[&str], limit: Duration) -> (Result<(), String>, u32) {
        let (mut turn, mut slept) = (answers.iter(), 0);
        let mut last = "";
        let done = ready(
            |_| {
                last = turn.next().copied().unwrap_or(last);
                Ok(last.to_owned())
            },
            |_| slept += 1,
            || limit,
        );
        (done.map_err(|error| error.to_string()), slept)
    }

    #[test]
    fn a_server_that_catches_up_is_waited_for() {
        let answers = ["wsrep_on\tON\n", WAITING, WAITING, "wsrep_ready\tON\n"];
        assert_eq!(waits(&answers, Duration::ZERO), (Ok(()), 2));
    }

    #[test]
    fn one_cut_off_for_good_fails_the_dump_and_says_why() {
        let why = "the database server here is not in step with the cluster's others (wsrep_cluster_status non-Primary, Initialized)";
        assert_eq!(
            waits(&["wsrep_on\tON\n", WAITING], READY_WAIT),
            (Err(why.to_owned()), 0)
        );
    }

    #[test]
    fn a_lone_server_is_not_waited_for_whatever_its_status_says() {
        for setting in ["wsrep_on\tOFF\n", ""] {
            assert_eq!(waits(&[setting, WAITING], READY_WAIT), (Ok(()), 0));
        }
    }
}
