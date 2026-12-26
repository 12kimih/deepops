//! Where a person stands against a rule, as every list of the rules has it.

use ct_site::rules::{GROUPS, by_id};
use ct_sys::exits::{AT_RISK, OK, UNKNOWN};
use ct_text::Json;
use ct_text::i18n::{Language, say};
use ct_text::json::{Map, object};

/// The mark of a figure whose source did not answer.
const UNREAD: &str = "?";
/// The schema of --json: a key is only added within one; one renamed or taken out is the next.
const SCHEMA: i64 = 1;
/// What a rule says of a person it has nothing on.
pub const NOTHING: &str = "해당 없음";

/// What a rule does about a person now, the most pressing first: a row of several places takes
/// its worst.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum State {
    /// The rule acts, now or at the time said.
    Act,
    /// Past a warning level.
    Warn,
    /// Its source did not answer.
    Unknown,
    Ok,
    /// Measured on another host alone.
    Elsewhere,
    /// Not run by this cluster.
    Off,
}

impl State {
    pub fn name(self) -> &'static str {
        match self {
            State::Act => "act",
            State::Warn => "warn",
            State::Unknown => UNREAD,
            State::Ok => "ok",
            State::Elsewhere => "elsewhere",
            State::Off => "off",
        }
    }

    pub fn is_risk(self) -> bool {
        matches!(self, State::Act | State::Warn)
    }
}

/// One place a rule measures a person at: a filesystem, a login node, an account, a mount.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Part {
    pub name: String,
    pub mine: String,
    pub limit: String,
    pub state: State,
    /// What happens next, and when; "" for nothing.
    pub when: String,
}

impl Part {
    pub fn new(
        name: impl Into<String>,
        mine: impl Into<String>,
        limit: impl Into<String>,
        state: State,
    ) -> Self {
        Part {
            name: name.into(),
            mine: mine.into(),
            limit: limit.into(),
            state,
            when: String::new(),
        }
    }

    #[must_use]
    pub fn when(self, when: impl Into<String>) -> Self {
        Part {
            when: when.into(),
            ..self
        }
    }

    fn to_json(&self) -> Json {
        object([
            ("name", self.name.as_str().into()),
            ("mine", self.mine.as_str().into()),
            ("limit", self.limit.as_str().into()),
            ("state", self.state.name().into()),
            ("when", self.when.as_str().into()),
        ])
    }
}

/// A person against one rule. Its texts are noun phrases in the language of the place they are
/// read in.
#[derive(Debug, Clone, PartialEq)]
pub struct Row {
    /// The rule's id.
    pub rule: &'static str,
    pub title: String,
    pub mine: String,
    pub limit: String,
    pub state: State,
    /// What happens next, and when; "" for nothing.
    pub when: String,
    /// The command that shows the detail.
    pub check: &'static str,
    pub detail: Map,
    /// Every place the rule is measured at; the row's own fields are the worst one's.
    pub parts: Vec<Part>,
}

impl Row {
    pub fn new(
        language: Language,
        rule: &'static str,
        mine: impl Into<String>,
        limit: impl Into<String>,
        state: State,
    ) -> Self {
        let (title, check) = by_id(rule).map_or((rule, ""), |rule| (rule.title, rule.check));
        Row {
            rule,
            title: say(language, title).to_owned(),
            mine: mine.into(),
            limit: limit.into(),
            state,
            when: String::new(),
            check,
            detail: Map::new(),
            parts: Vec::new(),
        }
    }

    #[must_use]
    pub fn when(self, when: impl Into<String>) -> Self {
        Row {
            when: when.into(),
            ..self
        }
    }

    /// A figure for scripts, under its own key.
    #[must_use]
    pub fn detail(mut self, key: &str, value: impl Into<Json>) -> Self {
        self.detail.insert(key, value.into());
        self
    }

    /// A rule this cluster does not run.
    pub fn off(language: Language, rule: &'static str) -> Self {
        Row::new(language, rule, "", "", State::Off)
    }

    /// A rule whose source did not answer, and why: a message, said in the language.
    pub fn unknown(language: Language, rule: &'static str, why: &str) -> Self {
        Row::new(language, rule, UNREAD, "", State::Unknown).when(say(language, why))
    }

    /// A rule measured at several places, each shown: the worst alone would hide the others.
    pub fn places(language: Language, rule: &'static str, parts: Vec<Part>) -> Self {
        let Some(worst) = parts.iter().min_by_key(|part| part.state) else {
            return Row::new(language, rule, "", "", State::Ok);
        };
        let mine = format!("{} {}", worst.name, worst.mine);
        let mine = ct_text::text::strip(&mine);
        let row =
            Row::new(language, rule, mine, &worst.limit, worst.state).when(worst.when.as_str());
        Row { parts, ..row }
    }

    /// Whether there is nothing of the person's to show: all is well, and neither a figure nor
    /// a place of theirs is in it.
    pub fn is_quiet(&self, language: Language) -> bool {
        self.state == State::Ok
            && self.parts.is_empty()
            && self.when.is_empty()
            && (self.mine.is_empty() || self.mine == say(language, NOTHING))
    }

    pub fn to_json(&self) -> Json {
        let parts: Vec<Json> = self.parts.iter().map(Part::to_json).collect();
        object([
            ("rule", self.rule.into()),
            ("title", self.title.as_str().into()),
            ("mine", self.mine.as_str().into()),
            ("limit", self.limit.as_str().into()),
            ("state", self.state.name().into()),
            ("when", self.when.as_str().into()),
            ("check", self.check.into()),
            ("detail", Json::Map(self.detail.clone())),
            ("parts", Json::List(parts)),
        ])
    }
}

/// The rows by what their rules are about, in the order every list of them has.
pub fn grouped<'a>(rows: &[&'a Row]) -> Vec<(&'static str, Vec<&'a Row>)> {
    let of = |group: &'static str| {
        let about = |row: &&Row| by_id(row.rule).is_some_and(|rule| rule.group == group);
        let found: Vec<&Row> = rows.iter().copied().filter(about).collect();
        (!found.is_empty()).then_some((group, found))
    };
    GROUPS.iter().filter_map(|&group| of(group)).collect()
}

/// At risk where a rule warns or acts; no answer where one is unknown and none at risk.
pub fn exit_status(rows: &[Row]) -> u8 {
    if rows.iter().any(|row| row.state.is_risk()) {
        AT_RISK
    } else if rows.iter().any(|row| row.state == State::Unknown) {
        UNKNOWN
    } else {
        OK
    }
}

/// The --json of a command: the keys every one has, then its own figures.
pub fn document(command: &str, user: &str, rows: &[Row], now: i64, figures: Map) -> Json {
    let rules: Vec<Json> = rows.iter().map(Row::to_json).collect();
    let mut document: Map = [
        ("schema", Json::Int(SCHEMA)),
        ("command", command.into()),
        ("user", user.into()),
        ("at", now.into()),
        ("status", i64::from(exit_status(rows)).into()),
        ("rules", Json::List(rules)),
    ]
    .into_iter()
    .collect();
    document.extend(figures);
    Json::Map(document)
}
