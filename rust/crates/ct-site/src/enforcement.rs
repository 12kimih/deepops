//! Whether a rule that takes something of a person's acts, or only says what it would.

use std::fmt;

use ct_sys::exits::Failure;
use ct_text::Json;

pub use crate::tables::REPORT_ONLY;

/// A rule's switch.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    /// It cancels, ends or removes, after its notices.
    Enforce,
    /// It works everything out and says it, and takes nothing.
    Report,
    /// It does not run.
    Off,
}

/// Which modes a reader takes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Allowed {
    /// A tool whose unit runs only when the rule is on.
    On,
    /// A setting, or a tool that also runs with the rule off.
    Any,
}

impl fmt::Display for Mode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Mode::Enforce => "enforce",
            Mode::Report => "report",
            Mode::Off => "off",
        })
    }
}

impl Mode {
    /// The mode a value names: true is enforce and false off, a setting written before the
    /// modes. `place` (a config's path, or "") and `name` say in the error where it stands.
    pub fn read(value: &Json, name: &str, place: &str, allowed: Allowed) -> Result<Mode, Failure> {
        let found = match value {
            Json::Bool(true) => Some(Mode::Enforce),
            Json::Bool(false) => Some(Mode::Off),
            Json::Str(text) => [Mode::Enforce, Mode::Report, Mode::Off]
                .into_iter()
                .find(|mode| mode.to_string() == *text),
            _ => None,
        };
        if let Some(mode) = found.filter(|mode| allowed == Allowed::Any || *mode != Mode::Off) {
            return Ok(mode);
        }
        let named = match allowed {
            Allowed::On => crate::tables::MODES,
            Allowed::Any => crate::tables::SETTINGS,
        };
        let place = if place.is_empty() {
            String::new()
        } else {
            format!("{place}: ")
        };
        // A false is the mode off by here, and the message says that.
        let said = found.map_or_else(
            || value.repr(),
            |mode| ct_text::text::repr(&mode.to_string()),
        );
        Err(Failure::CannotRun(format!(
            "{place}{name} is one of {}, not {said}",
            named.join(", ")
        )))
    }

    /// Refuses to do what takes something unless the rule is on enforce: asked by the function
    /// that takes, so no caller can make a report run take by forgetting to ask.
    pub fn require(self, what: &str) -> Result<(), Failure> {
        if self == Mode::Enforce {
            return Ok(());
        }
        Err(Failure::CannotRun(format!(
            "{what}: the rule is on {self}, not {}: nothing is taken",
            Mode::Enforce
        )))
    }
}
