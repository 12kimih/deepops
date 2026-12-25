//! The start and the end of a program.

use std::process::ExitCode;

use ct_sys::exits::Failure;
use ct_sys::{output, signals};

/// The words after the program's name. One that is no UTF-8 is read with its odd bytes
/// replaced: no option, file or name of ours has any.
pub fn own_arguments() -> Vec<String> {
    std::env::args_os()
        .skip(1)
        .map(|word| word.to_string_lossy().into_owned())
        .collect()
}

/// Runs a program's body to its exit status, with the failures every command shares, each as
/// one line and with its status. Ctrl-C and a reader that has gone end quietly.
pub fn run_main(name: &str, body: impl FnOnce() -> Result<u8, Failure>) -> ExitCode {
    let done = signals::catch_interrupt()
        .map_err(|error| Failure::File { path: None, error })
        .and_then(|()| body());
    ExitCode::from(done.unwrap_or_else(|failure| {
        let (status, said) = failure.status();
        if said {
            output::say(&format!("{name}: {failure}"));
        }
        status
    }))
}
