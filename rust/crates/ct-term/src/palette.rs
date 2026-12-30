//! What each colour means, and its value in each flavour.
//!
//! Hue is spent only on meaning (a state, a load, what is yours). How important a plain value
//! is goes by brightness, on the ladder text, sub, muted, faint.

use crate::tables::{COLOURS, DEFAULT_FLAVOUR, FLAVOURS, TEAMS};

/// What a colour says. A style is one of these, never a colour by name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Role {
    /// Primary values.
    Text,
    /// Secondary values.
    Sub,
    /// Column headers.
    Head,
    /// Values that matter less: totals, pending rows.
    Muted,
    /// Idle, not applicable.
    Faint,
    /// Rules and the troughs of bars.
    Rule,
    /// Section headings.
    Acc,
    /// Pool headings and command names.
    Part,
    /// Node names.
    Node,
    /// Yours: your jobs, the `QoS` you may use.
    Own,
    /// Running, lightly loaded.
    Ok,
    /// Pending, half loaded.
    Warn,
    /// Suspended, heavily loaded.
    Hot,
    /// Failed, saturated, down.
    Crit,
    /// Completing, paths and links.
    Info,
    /// Completed.
    Done,
}

/// A set of colours, by its place in the palettes' table.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Flavour(usize);

impl Default for Flavour {
    fn default() -> Self {
        Flavour(DEFAULT_FLAVOUR)
    }
}

impl Flavour {
    pub fn all() -> impl Iterator<Item = Flavour> {
        (0..FLAVOURS.len()).map(Flavour)
    }

    /// The flavour of a name in any case, frappé spelled either way.
    pub fn named(name: &str) -> Option<Flavour> {
        let name = name.to_lowercase().replace('é', "e");
        Flavour::all().find(|flavour| flavour.name() == name)
    }

    pub fn name(self) -> &'static str {
        FLAVOURS.get(self.0).copied().unwrap_or_default()
    }

    /// The colour of a role, 0xRRGGBB.
    pub(crate) fn colour(self, role: Role) -> u32 {
        let row = COLOURS.iter().find(|(listed, _)| *listed == role);
        row.and_then(|(_, colours)| colours.get(self.0))
            .copied()
            .unwrap_or(0)
    }

    /// The colour of a team by its place among the cluster's; a team past the last has none
    /// rather than another's.
    pub(crate) fn team(self, place: usize) -> Option<u32> {
        TEAMS.get(place)?.get(self.0).copied()
    }
}
