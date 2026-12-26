//! What a window remembers from one look to the next.

use std::{fs, io};

use ct_sys::exits::{Failure, reason};
use ct_sys::files::write_atomic;
use ct_sys::kept;
use ct_text::Json;
use ct_text::json::{Map, Style, dumps, object};

use super::config::Config;
use super::moment::Moment;
use crate::folders;

/// How far the window came.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Phase {
    /// Its start has not come, or was not run.
    Idle,
    Running,
    /// For the administrators' own work.
    Waiting,
    Done,
    /// Over with a work not done.
    Skipped,
    Held,
    /// Called off, never confirmed.
    Unconfirmed,
}

impl Phase {
    pub(super) const ALL: [Phase; 7] = [
        Phase::Idle,
        Phase::Running,
        Phase::Waiting,
        Phase::Done,
        Phase::Skipped,
        Phase::Held,
        Phase::Unconfirmed,
    ];

    pub(super) fn word(self) -> &'static str {
        match self {
            Phase::Idle => "idle",
            Phase::Running => "running",
            Phase::Waiting => "waiting",
            Phase::Done => "done",
            Phase::Skipped => "skipped",
            Phase::Held => "held",
            Phase::Unconfirmed => "unconfirmed",
        }
    }
}

/// What the state holds, each by its name in the file: a flag asked for by a name nobody sets
/// would read as unset, and a work be carried twice.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Key {
    /// The start of the window it is of.
    Window,
    Phase,
    /// Why it is in that phase, and since when.
    Why,
    At,
    /// The end that holds.
    End,
    /// The start ran whole: what the works need stopped was told to stop.
    Prepared,
    /// The works were begun.
    Carried,
    /// The go-ahead on record.
    Confirmed,
    /// The window the administrators were told has lost its go-ahead.
    Lost,
    Steps,
    Marks,
    Notes,
    Skipped,
    /// Who was told what.
    Told,
    /// The Slack member of each login looked up.
    Members,
    /// When jobs were last looked for whose owners are told.
    Looked,
    /// The times before the start the status channel was reminded at.
    Reminded,
    /// The works that change things now, or were cut short.
    Work,
}

impl Key {
    fn word(self) -> &'static str {
        match self {
            Key::Window => "window",
            Key::Phase => "phase",
            Key::Why => "why",
            Key::At => "at",
            Key::End => "end",
            Key::Prepared => "prepared",
            Key::Carried => "carried",
            Key::Confirmed => "confirmed",
            Key::Lost => "lost",
            Key::Steps => "steps",
            Key::Marks => "marks",
            Key::Notes => "notes",
            Key::Skipped => "skipped",
            Key::Told => "told",
            Key::Members => "members",
            Key::Looked => "looked",
            Key::Reminded => "reminded",
            Key::Work => "work",
        }
    }
}

/// An edge of a work that must be seen to end.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Edge {
    Begin,
    End,
}

impl Edge {
    pub(super) fn word(self) -> &'static str {
        match self {
            Edge::Begin => "begin",
            Edge::End => "end",
        }
    }
}

/// The state, written back with whatever another version of this program put in it.
#[derive(Debug, Clone)]
pub(super) struct State(Map);

impl State {
    /// The state of a window that was never looked at.
    pub(super) fn blank() -> Self {
        State(Map::new())
    }

    /// The state on file, a new one where there is none. One that is damaged or cannot be read is
    /// none, with why: whether the logins are closed, what a work has begun and whether the
    /// administrators gave their go-ahead stand in it alone.
    pub(super) fn load(config: &Config) -> Result<Self, String> {
        let path = &config.state_file;
        let read = match fs::read(path) {
            Ok(bytes) => kept::object(String::from_utf8_lossy(&bytes).into_owned().into_bytes()),
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(Map::new()),
            Err(error) => Err(format!("not read ({})", reason(&error))),
        };
        let mut state = State(read.map_err(|why| {
            format!(
                "{}: {why}: nothing done; put it right, or move it away to begin the window anew",
                path.display()
            )
        })?);
        let nothing = || Json::Map(Map::new());
        if state.get(Key::Window).as_str() != Some(&config.start) {
            // Who was told, and a work cut short, are remembered from one window to the next.
            let before = std::mem::replace(&mut state, State(Map::new()));
            state.set(Key::Window, config.start.as_str());
            state.set(Key::Phase, Phase::Idle.word());
            for key in [Key::Told, Key::Work] {
                state.set(key, before.find(key).cloned().unwrap_or_else(nothing));
            }
        }
        if state.is(Phase::Idle) && !state.flag(Key::Prepared) {
            // One changed before the start is the end now.
            state.set(Key::End, config.end.as_str());
        }
        for (key, empty) in [
            (Key::Steps, Json::List(Vec::new())),
            (Key::Marks, nothing()),
            (Key::Told, nothing()),
            (Key::Work, nothing()),
            (Key::Notes, Json::List(Vec::new())),
            (Key::Skipped, Json::List(Vec::new())),
            (Key::End, config.end.as_str().into()),
        ] {
            if state.find(key).is_none() {
                state.set(key, empty);
            }
        }
        Ok(state)
    }

    pub(super) fn save(&self, config: &Config) -> Result<(), Failure> {
        let path = &config.state_file;
        if let Some(directory) = path.parent() {
            folders::make(directory, 0o777)?;
        }
        let style = Style {
            indent: Some(1),
            sort_keys: true,
            ..Style::default()
        };
        let text = dumps(&Json::Map(self.0.clone()), style) + "\n";
        write_atomic(path, &text, 0o600)
    }

    fn find(&self, key: Key) -> Option<&Json> {
        self.0.get(key.word())
    }

    pub(super) fn get(&self, key: Key) -> &Json {
        self.find(key).unwrap_or(&Json::Null)
    }

    pub(super) fn set(&mut self, key: Key, value: impl Into<Json>) {
        self.0.insert(key.word(), value.into());
    }

    /// Changes the map under a key; what the change gives.
    pub(super) fn change<T>(&mut self, key: Key, change: impl FnOnce(&mut Map) -> T) -> T {
        let mut map = match self.0.remove(key.word()) {
            Some(Json::Map(map)) => map,
            _ => Map::new(),
        };
        let done = change(&mut map);
        self.set(key, Json::Map(map));
        done
    }

    pub(super) fn push(&mut self, key: Key, value: impl Into<Json>) {
        let mut list = self.get(key).items().to_vec();
        list.push(value.into());
        self.set(key, Json::List(list));
    }

    pub(super) fn flag(&self, key: Key) -> bool {
        self.get(key).truthy()
    }

    /// The phase as it is written: a word another version wrote is shown, and is none of ours.
    pub(super) fn phase(&self) -> &str {
        self.get(Key::Phase).text()
    }

    pub(super) fn is(&self, phase: Phase) -> bool {
        self.phase() == phase.word()
    }

    pub(super) fn is_over(&self) -> bool {
        [Phase::Done, Phase::Skipped, Phase::Unconfirmed]
            .into_iter()
            .any(|phase| self.is(phase))
    }

    /// Whether the window's start ran and it is not over: something may be stopped, and a work
    /// half done.
    pub(super) fn is_under_way(&self) -> bool {
        !self.is_over() && (!self.is(Phase::Idle) || self.flag(Key::Prepared))
    }

    /// The end that holds: the one confirmed, moved by an extension or a hold.
    pub(super) fn end(&self) -> &str {
        self.get(Key::End).text()
    }

    /// The window the go-ahead on record is for.
    pub(super) fn go_ahead(&self) -> &[Json] {
        self.get(Key::Confirmed).get("window").items()
    }

    pub(super) fn confirm(&mut self, window: Json, who: &str, now: Moment) {
        let given = object([
            ("window", window),
            ("by", who.into()),
            ("at", now.minute().into()),
        ]);
        self.set(Key::Confirmed, given);
    }

    pub(super) fn notes(&self) -> Vec<&str> {
        self.get(Key::Notes)
            .items()
            .iter()
            .map(Json::text)
            .collect()
    }

    /// Something an administrator should read that does not stop the window.
    pub(super) fn note(&mut self, text: &str) {
        if !self.notes().contains(&text) {
            self.push(Key::Notes, text);
        }
    }

    /// Each work that was not carried, with why.
    pub(super) fn skipped(&self) -> Vec<(String, String)> {
        let skipped = self.get(Key::Skipped).items().iter();
        let text = |pair: &Json, n: usize| {
            let part = pair.items().get(n);
            part.map(Json::text).unwrap_or_default().to_owned()
        };
        skipped.map(|pair| (text(pair, 0), text(pair, 1))).collect()
    }

    pub(super) fn skip(&mut self, work: &str, why: &str) {
        let pair = (work.to_owned(), why.to_owned());
        if !self.skipped().contains(&pair) {
            self.push(Key::Skipped, vec![pair.0, pair.1]);
        }
    }

    /// Whether a work's own mark says it was seen to end.
    pub(super) fn has_ended(&self, work: &str) -> bool {
        let mark = self.get(Key::Marks).get(work);
        mark.find(Edge::End.word()).is_some()
    }
}
