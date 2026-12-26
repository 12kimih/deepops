//! What the limit goes by, from the file its role writes.

use std::path::PathBuf;

use ct_site::config::{self, Error, Keys, Kind};
use ct_text::Json;
use ct_text::number::{ceil, float, round_to};

pub(super) const MINUTE: i64 = 60;
const HOUR: f64 = 3600.0;
const KEYS: Keys<'static> = Keys {
    needed: &[
        ("mode", Kind::Text),
        ("window_minutes", Kind::Whole),
        ("refuse_sessions", Kind::Whole),
        ("block_minutes", Kind::Whole),
        ("block_max_minutes", Kind::Whole),
        ("exempt_users", Kind::List),
        ("state_dir", Kind::Text),
        ("textfile", Kind::Text),
        ("docs_url", Kind::Text),
    ],
    // The warn level is asked for by name below; a config from before blocks grew has neither of
    // the others, and none grows.
    optional: &[
        ("warn_fraction", Kind::Number),
        ("block_factor", Kind::Number),
        ("repeat_hours", Kind::Number),
    ],
    retired: &["warn_sessions"],
};
/// A block grows no further than so many repeats would make it.
const REPEATS: i64 = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Mode {
    Refuse,
    /// Counted and shown, never refused: a first deploy that measures before it acts.
    Warn,
}

#[derive(Debug, Clone)]
pub(super) struct Config {
    pub(super) mode: Mode,
    pub(super) window_minutes: i64,
    pub(super) warn_sessions: usize,
    pub(super) refuse_sessions: usize,
    pub(super) block_minutes: i64,
    pub(super) block_max_minutes: i64,
    pub(super) block_factor: f64,
    pub(super) repeat_hours: f64,
    pub(super) exempt: Vec<String>,
    pub(super) state_dir: PathBuf,
    pub(super) textfile: PathBuf,
    pub(super) docs_url: String,
}

/// The sessions in the window at which a person is warned: a share of the level of refusal, up
/// to a whole session (never past it by a float's last digit), at least one.
pub fn warn_sessions(refuse: i64, share: f64) -> i64 {
    ceil(round_to(float(refuse) * share, 9)).max(1)
}

impl Config {
    pub(super) fn load(path: &str) -> Result<Self, Error> {
        let given = config::require(path, KEYS)?;
        let wrong = |what: &str| {
            Err(Error::Wrong {
                path: path.to_owned(),
                what: what.to_owned(),
            })
        };
        let text = |key: &str| given.get(key).map_or("", Json::text).to_owned();
        let whole = |key: &str| given.get(key).and_then(Json::as_int).unwrap_or(i64::MAX);
        let number = |key: &str| given.get(key).and_then(Json::as_float);
        let Some(share) = number("warn_fraction") else {
            return wrong("warn_fraction is missing");
        };
        let refuse = whole("refuse_sessions");
        let warn = warn_sessions(refuse, share);
        let mode = match text("mode").as_str() {
            "refuse" => Mode::Refuse,
            "warn" => Mode::Warn,
            _ => return wrong("mode is one of refuse, warn"),
        };
        if warn > refuse {
            return wrong("warn_sessions is above 0 and at most refuse_sessions");
        }
        let (block_minutes, block_max_minutes) =
            (whole("block_minutes"), whole("block_max_minutes"));
        if !(1..=block_max_minutes).contains(&block_minutes) {
            return wrong("block_minutes is above 0 and at most block_max_minutes");
        }
        let block_factor = number("block_factor").unwrap_or(1.0);
        let repeat_hours = number("repeat_hours").unwrap_or(0.0);
        if block_factor < 1.0 || repeat_hours < 0.0 {
            return wrong("block_factor is at least 1 and repeat_hours at least 0");
        }
        let sessions = |n: i64| usize::try_from(n).unwrap_or(usize::MAX);
        let exempt = given
            .get("exempt_users")
            .map(Json::items)
            .unwrap_or_default();
        Ok(Config {
            mode,
            window_minutes: whole("window_minutes"),
            warn_sessions: sessions(warn),
            refuse_sessions: sessions(refuse),
            block_minutes,
            block_max_minutes,
            block_factor,
            repeat_hours,
            exempt: exempt
                .iter()
                .filter_map(Json::as_str)
                .map(str::to_owned)
                .collect(),
            state_dir: text("state_dir").into(),
            textfile: text("textfile").into(),
            docs_url: text("docs_url"),
        })
    }

    /// The window the sessions are counted in, in seconds.
    pub(super) fn window(&self) -> i64 {
        self.window_minutes.saturating_mul(MINUTE)
    }

    /// How long a block lasts that is so many repeats after the first: longer by the factor for
    /// each, up to the longest.
    pub(super) fn block_seconds(&self, repeats: i64) -> f64 {
        let grown = float(self.block_minutes) * self.block_factor.powf(float(repeats.min(REPEATS)));
        grown.min(float(self.block_max_minutes)) * float(MINUTE)
    }

    /// Whether a block that starts now is a repeat of the one that ended then (0: none did).
    pub(super) fn repeats(&self, ended: f64, now: f64) -> bool {
        ended != 0.0 && now - ended < self.repeat_hours * HOUR
    }
}
