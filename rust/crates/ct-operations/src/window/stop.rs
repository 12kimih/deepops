//! What ends a work, or the window's run, before it is done.

use ct_sys::exits::Failure;

use crate::ended;

#[derive(Debug, thiserror::Error)]
pub(super) enum Stop {
    /// A work not carried: something was not as expected, and nothing was changed that is not put
    /// back.
    #[error("{0}")]
    Skip(String),
    /// A state nobody can vouch for: the cluster stays closed and the administrators are called.
    #[error("{0}")]
    Hold(String),
    /// Slurm does not say how the reservation stands: not known to be open, nor a reason to keep
    /// the cluster closed for longer. The next look asks again.
    #[error("{0}")]
    Unanswered(String),
    /// The window may not take what it was about to.
    #[error("{0}")]
    Refused(String),
    /// Anything else: a file, Ctrl-C.
    #[error("{}", ended::words(.0))]
    Failed(#[from] Failure),
}

impl Stop {
    /// The same for whoever ran the command.
    pub(super) fn failure(self) -> Failure {
        match self {
            Stop::Failed(failure) => failure,
            other => Failure::CannotRun(other.to_string()),
        }
    }

    /// Whether a failure ends the program at once: Ctrl-C, a reader that has gone.
    pub(super) fn is_last(failure: &Failure) -> bool {
        matches!(
            failure,
            Failure::Stopped { .. } | Failure::Closed | Failure::Exit(_)
        )
    }
}
