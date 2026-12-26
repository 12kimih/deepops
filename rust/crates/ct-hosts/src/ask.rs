//! What a program of the host answers.

use std::env;
use std::path::Path;
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, Failed, How};
use nix::unistd::{AccessFlags, access};

/// A program's standard output; any end but status 0 is no answer.
pub(crate) fn answer(argv: &[&str], timeout: Duration) -> Result<String, Failed> {
    answer_and_errors(argv, timeout).map(|(answer, _)| answer)
}

/// [`answer`], and what the program said on standard error beside it.
pub(crate) fn answer_and_errors(
    argv: &[&str],
    timeout: Duration,
) -> Result<(String, String), Failed> {
    let done = Call::new(argv.iter().copied(), timeout).check()?.text();
    Ok((done.stdout, done.stderr))
}

/// Why a program was not even started: the time for all of them is over.
pub(crate) fn out_of_time(argv: &[&str], budget: Duration) -> Failed {
    Failed {
        argv: argv.iter().map(|word| (*word).to_owned()).collect(),
        how: How::Timeout(budget),
    }
}

/// How a program of ours ends that is nothing without another's answer: one that is not
/// installed is named as a missing file is.
pub(crate) fn failure(failed: Failed) -> Failure {
    match failed {
        Failed {
            argv,
            how: How::NotStarted(error),
        } => Failure::file(argv.first().map(String::as_str).unwrap_or_default(), error),
        failed => Failure::NoAnswer(failed.to_string()),
    }
}

/// Whether a program can be started: by its path, or found in one of the directories of PATH.
pub(crate) fn is_there(program: &str) -> bool {
    let runs = |path: &Path| path.is_file() && access(path, AccessFlags::X_OK).is_ok();
    if program.contains('/') {
        return runs(Path::new(program));
    }
    let path = env::var_os("PATH").unwrap_or_else(|| "/bin:/usr/bin".into());
    env::split_paths(&path).any(|directory| runs(&directory.join(program)))
}
