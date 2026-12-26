//! A text view kept up to date in the terminal window, as watch(1) and top(1) keep theirs.
//!
//! It is drawn on the terminal's alternate screen, so the scrollback keeps what stood there
//! before. A view longer than the window is moved through with the keys of less(1) and top(1).
//! Where the output is no terminal each frame is printed after the one before.

use std::env;
use std::io;
use std::os::fd::AsFd as _;
use std::panic;
use std::sync::{Mutex, Once, PoisonError};
use std::time::{Duration, Instant};

use ct_sys::exits::Failure;
use ct_sys::time::deadline;
use ct_sys::{output, signals};
use ct_text::number;
use nix::poll::{PollFd, PollFlags, poll};
use rustix::termios::{
    LocalModes, OptionalActions, SpecialCodeIndex, Termios, tcgetattr, tcgetwinsize, tcsetattr,
};

use crate::tables::KEYS;

// xterm's control sequences: the alternate screen, the cursor hidden, no wrapping at the right
// edge (a line too wide never takes a second row).
const ENTER: &str = "\x1b[?1049h\x1b[?25l\x1b[?7l";
const LEAVE: &str = "\x1b[?7h\x1b[?25h\x1b[?1049l";
const HOME: &str = "\x1b[H";
const END_LINE: &str = "\x1b[K";
const END_SCREEN: &str = "\x1b[J";
/// Between two looks at the window's size.
const LOOK: Duration = Duration::from_millis(500);
/// The window where nothing tells its size.
const FALLBACK: (usize, usize) = (80, 24);

/// The columns and lines of the terminal standard output is; None where it is none.
pub(crate) fn window_size() -> Option<(usize, usize)> {
    tcgetwinsize(io::stdout())
        .ok()
        .map(|size| (usize::from(size.ws_col), usize::from(size.ws_row)))
}

/// The columns and lines to draw in: $COLUMNS and $LINES, else the terminal's, else a fallback.
pub fn terminal_size(fallback: (usize, usize)) -> (usize, usize) {
    let named = |name| {
        env::var(name)
            .ok()
            .and_then(|text| number::parse_int(&text))
            .filter(|&n| n > 0)
    };
    let [columns, lines] =
        ["COLUMNS", "LINES"].map(|name| named(name).and_then(|n| usize::try_from(n).ok()));
    let window = window_size().unwrap_or(fallback);
    (columns.unwrap_or(window.0), lines.unwrap_or(window.1))
}

/// The actions the bytes read from a terminal ask for, in order.
pub fn keys_in(data: &[u8]) -> Vec<&'static str> {
    let mut actions = Vec::new();
    let mut rest = data;
    while !rest.is_empty() {
        let longest = KEYS
            .iter()
            .filter(|(key, _)| rest.starts_with(key))
            .max_by_key(|(key, _)| key.len());
        actions.extend(longest.map(|&(_, action)| action));
        rest = rest
            .get(longest.map_or(1, |(key, _)| key.len())..)
            .unwrap_or_default();
    }
    actions
}

/// The first line shown after an action, of `total` lines in a window of `rows`.
pub fn moved(action: Option<&str>, top: usize, rows: usize, total: usize) -> usize {
    let top = match action {
        Some("up") => top.saturating_sub(1),
        Some("down") => top.saturating_add(1),
        Some("page up") => top.saturating_sub(rows),
        Some("page down") => top.saturating_add(rows),
        Some("top") => top.saturating_sub(total),
        Some("bottom") => top.saturating_add(total),
        _ => top,
    };
    top.min(total.saturating_sub(rows))
}

/// Whether the view goes on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reader {
    Stays,
    /// Quit was pressed, or the terminal is gone.
    Left,
}

/// The settings of the terminal a view has, for a panic to give it back: a panic ends the
/// program at once, and nothing is dropped. None while no view has it.
static HELD: Mutex<Option<Settings>> = Mutex::new(None);

/// The terminal's own settings, while keys are read one by one; None where none are.
#[derive(Debug, Clone)]
struct Settings(Option<Termios>);

impl Settings {
    fn give_back(self) {
        // A terminal that is gone has nothing to be given back.
        drop(output::write(LEAVE));
        if let Some(kept) = self.0 {
            _ = tcsetattr(io::stdin(), OptionalActions::Drain, &kept);
        }
    }
}

/// What a view holds, taken from it.
fn taken_back() -> Option<Settings> {
    // Whoever panicked with the lock had not changed what is in it by half.
    HELD.lock().unwrap_or_else(PoisonError::into_inner).take()
}

/// From here on a panic gives the terminal back before it says anything: its words would go
/// with the alternate screen, and the shell after them would show nothing that is typed.
fn give_back_on_panic() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        let said = panic::take_hook();
        panic::set_hook(Box::new(move |why| {
            if let Some(held) = taken_back() {
                held.give_back();
            }
            said(why);
        }));
    });
}

/// The view, which has the terminal from its start until it is dropped.
#[derive(Debug)]
#[must_use = "dropped, it gives the terminal back"]
pub struct Live {
    /// Whether standard output is a terminal, drawn over rather than printed to.
    pub screen: bool,
    top: usize,
    /// Whether keys are read one by one.
    keyed: bool,
}

impl Live {
    pub fn start() -> Result<Self, Failure> {
        let mut live = Live {
            screen: output::is_terminal(),
            top: 0,
            keyed: false,
        };
        if live.screen {
            signals::catch_all().map_err(|error| Failure::File { path: None, error })?;
            give_back_on_panic();
            live.take()?;
        }
        Ok(live)
    }

    fn take(&mut self) -> Result<(), Failure> {
        let kept = tcgetattr(io::stdin()).ok();
        self.keyed = kept.is_some();
        // Before anything of it is changed: what fails half way is given back too.
        *HELD.lock().unwrap_or_else(PoisonError::into_inner) = Some(Settings(kept.clone()));
        if let Some(mut settings) = kept {
            // Keys come one by one and unseen; Ctrl-C and Ctrl-Z stay signals.
            settings
                .local_modes
                .remove(LocalModes::ECHO | LocalModes::ICANON);
            settings.special_codes[SpecialCodeIndex::VMIN] = 1;
            settings.special_codes[SpecialCodeIndex::VTIME] = 0;
            tcsetattr(io::stdin(), OptionalActions::Flush, &settings).map_err(|error| {
                Failure::File {
                    path: None,
                    error: error.into(),
                }
            })?;
        }
        output::write(ENTER)
    }

    fn give_back(&mut self) {
        if let Some(held) = taken_back() {
            held.give_back();
        }
        self.keyed = false;
    }

    /// Shows the text for so long, with the status on the row under it.
    pub fn show(&mut self, text: &str, status: &str, time: Duration) -> Result<Reader, Failure> {
        if !self.screen {
            output::write(&format!("{text}\n  {status}, Ctrl-C to stop\n"))?;
            signals::sleep(time)?;
            return Ok(Reader::Stays);
        }
        let until = deadline(time);
        let lines: Vec<&str> = text.trim_end_matches('\n').split('\n').collect();
        let mut drawn = None;
        loop {
            signals::check()?;
            if signals::paused() {
                self.give_back();
                signals::stop_here().map_err(|error| Failure::File { path: None, error })?;
                self.take()?;
                drawn = None;
            }
            let size = terminal_size(FALLBACK);
            let rows = size.1.saturating_sub(1).max(1);
            self.top = moved(None, self.top, rows, lines.len());
            if drawn != Some((size, self.top)) {
                self.draw(&lines, status, rows)?;
                drawn = Some((size, self.top));
            }
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(Reader::Stays);
            }
            for action in self.asked(left.min(LOOK))? {
                if action == "quit" {
                    return Ok(Reader::Left);
                }
                self.top = moved(Some(action), self.top, rows, lines.len());
            }
        }
    }

    fn draw(&self, lines: &[&str], status: &str, rows: usize) -> Result<(), Failure> {
        let seen: Vec<&str> = lines.iter().skip(self.top).take(rows).copied().collect();
        let place = if lines.len() > rows {
            let last = self.top + seen.len();
            format!(
                "{}-{last} of {} lines (arrows, PgUp, PgDn), ",
                self.top + 1,
                lines.len()
            )
        } else {
            String::new()
        };
        let blank = std::iter::repeat_n("", rows.saturating_sub(seen.len()));
        let rows = seen.into_iter().chain(blank);
        let body: String = rows.flat_map(|line| [line, END_LINE, "\r\n"]).collect();
        output::write(&format!(
            "{HOME}{body}  {place}{status}, q to stop{END_LINE}{END_SCREEN}"
        ))
    }

    /// The actions of the keys pressed within a time, as soon as there are any.
    fn asked(&self, time: Duration) -> Result<Vec<&'static str>, Failure> {
        if !self.keyed {
            signals::sleep(time)?;
            return Ok(Vec::new());
        }
        let stdin = io::stdin();
        let mut keys = [PollFd::new(stdin.as_fd(), PollFlags::POLLIN)];
        // A signal ends the wait too; the loop above looks at it.
        if !matches!(poll(&mut keys, signals::milliseconds(time)), Ok(1..)) {
            return Ok(Vec::new());
        }
        let mut data = [0; 256];
        match nix::unistd::read(&stdin, &mut data) {
            Ok(count) if count > 0 => Ok(keys_in(data.get(..count).unwrap_or_default())),
            _ => Ok(vec!["quit"]),
        }
    }
}

impl Drop for Live {
    fn drop(&mut self) {
        if self.screen {
            self.give_back();
        }
    }
}
