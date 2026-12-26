//! systemctl, which must do what it is asked.

use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, Failed, How};
use ct_sys::signals;

use crate::said::died;

const TIMEOUT: Duration = Duration::from_mins(1);

fn call(words: &[&str]) -> Call {
    let argv = ["systemctl"].into_iter().chain(words.iter().copied());
    Call::new(argv, TIMEOUT)
}

/// The end of a program of a name whose systemctl failed.
fn failed(name: &str, failure: Failed) -> Failure {
    match failure.how {
        How::NotStarted(error) => {
            Failure::file(failure.argv.first().cloned().unwrap_or_default(), error)
        }
        How::Stopped => signals::check().err().unwrap_or(Failure::Closed),
        How::Ended(_) | How::Timeout(_) => died(name, &failure.to_string()),
    }
}

/// What systemctl says to these words.
pub(crate) fn ask(name: &str, words: &[&str]) -> Result<String, Failure> {
    let done = call(words).check().map_err(|why| failed(name, why))?;
    Ok(done.text().stdout)
}

/// Has systemctl do something; what it says goes where this program's own words go.
pub(crate) fn act(name: &str, words: &[&str]) -> Result<(), Failure> {
    let done = call(words).inherit().check();
    done.map(drop).map_err(|why| failed(name, why))
}

/// Sets properties of a unit for this boot alone: what this boot found, never a stale figure for
/// the next.
pub(crate) fn set(name: &str, unit: &str, settings: &[&str]) -> Result<(), Failure> {
    let words = ["set-property", "--runtime", unit].into_iter();
    act(
        name,
        &words.chain(settings.iter().copied()).collect::<Vec<_>>(),
    )
}
