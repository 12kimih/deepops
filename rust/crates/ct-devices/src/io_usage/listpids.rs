//! Which job each process of this node is in, by Slurm's own word.

use std::collections::HashMap;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, outcome};
use ct_sys::{output, signals};
use ct_text::text::{all_digits, lines, words};

/// It asks each slurmstepd of the node over its socket: one that hangs must not take the run
/// with it.
const TIMEOUT: Duration = Duration::from_secs(15);

/// The job id of every process Slurm tracks here, by the process' number; None when scontrol
/// fails, which is said.
pub(crate) fn ask(scontrol: &str) -> Result<Option<HashMap<String, String>>, Failure> {
    let done = outcome(Call::new([scontrol, "listpids"], TIMEOUT));
    signals::check()?;
    let rows = lines(&done.stdout);
    let header = rows.first().map(|line| words(line)).unwrap_or_default();
    let column = |name: &str| header.iter().position(|word| *word == name);
    let columns = column("PID").zip(column("JOBID"));
    let Some((pid, job)) = columns.filter(|_| done.status == 0) else {
        let why = lines(&done.stderr).last().map(|&line| line.to_owned());
        let why = why.unwrap_or_else(|| format!("exit {}, no PID JOBID header", done.status));
        // BUG(port): fs-usage asks through this too, and its journal then blames io-usage.
        output::say(&format!(
            "io-usage: {scontrol} listpids: {why}; job ids unknown"
        ));
        return Ok(None);
    };
    let mut found = HashMap::new();
    for row in rows.iter().skip(1).map(|line| words(line)) {
        let (Some(&pid), Some(&job)) = (row.get(pid), row.get(job)) else {
            continue;
        };
        // "-" for a process of no job; a row of another shape is no answer.
        if row.len() == header.len() && all_digits(pid) && job != "-" {
            found.insert(pid.to_owned(), job.to_owned());
        }
    }
    Ok(Some(found))
}
