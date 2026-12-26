//! One option of a command, and the values a command line gave.

use ct_site::Site;
use ct_text::Json;
use indexmap::IndexMap;

use crate::tables::FEATURES;

/// A text that may name a part of the cluster only where the cluster runs it: pieces, each
/// with the feature it needs. The help of a cluster without a scratch space names no scratch
/// files.
#[derive(Debug, Clone, Default)]
pub struct Said(Vec<(Option<&'static str>, String)>);

impl From<&str> for Said {
    fn from(text: &str) -> Self {
        Said(vec![(None, text.to_owned())])
    }
}

impl From<String> for Said {
    fn from(text: String) -> Self {
        Said(vec![(None, text)])
    }
}

impl Said {
    #[must_use]
    pub fn and(mut self, text: &str) -> Self {
        self.0.push((None, text.to_owned()));
        self
    }

    /// Another text after this one, its own pieces kept.
    #[must_use]
    pub fn then(mut self, other: Said) -> Self {
        self.0.extend(other.0);
        self
    }

    /// A piece for a cluster that runs a feature (`FEATURES` of the Python's cli).
    #[must_use]
    pub fn and_where(mut self, feature: &'static str, text: &str) -> Self {
        self.0.push((Some(feature), text.to_owned()));
        self
    }

    pub fn here(&self, site: &Site) -> String {
        let said = self
            .0
            .iter()
            .filter(|(feature, _)| feature.is_none_or(|feature| runs(site, feature)));
        said.map(|(_, text)| text.as_str()).collect()
    }
}

/// Whether the cluster runs a feature: by the site fact that is set while it does, or where no
/// file says (a copy run elsewhere).
fn runs(site: &Site, feature: &str) -> bool {
    let fact = FEATURES
        .iter()
        .find(|(name, _)| *name == feature)
        .map(|&(_, fact)| fact);
    fact.and_then(|fact| site.find(fact))
        .is_none_or(Json::truthy)
}

/// What an option's value may be.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Value {
    On(bool),
    Text(String),
}

impl Value {
    /// As --help says a default: on, off or the value.
    pub(crate) fn said(&self) -> &str {
        match self {
            Value::On(true) => "on",
            Value::On(false) => "off",
            Value::Text(text) => text,
        }
    }
}

impl From<bool> for Value {
    fn from(on: bool) -> Self {
        Value::On(on)
    }
}

impl From<&str> for Value {
    fn from(text: &str) -> Self {
        Value::Text(text.to_owned())
    }
}

/// How an option is written on the command line.
#[derive(Debug, Clone)]
pub enum Takes {
    /// Nothing: it is there or not.
    Nothing,
    /// Nothing, with a --no- form.
    Switch {
        default: bool,
    },
    /// Nothing: it stands for a value of another option (its `dest`).
    Constant(&'static str),
    Value(Taken),
    /// The argument itself, without a dash.
    Positional {
        required: bool,
    },
}

/// Whether a text is a value an option takes.
pub type Check = fn(&str) -> bool;

/// The value an option takes.
#[derive(Debug, Clone, Default)]
pub struct Taken {
    pub default: Option<&'static str>,
    pub choices: &'static [&'static str],
    /// What the value is called where it is refused, and whether it is one.
    pub check: Option<(String, Check)>,
}

/// One option. Aliases are accepted and never shown; so are renamed flags, whose use says the
/// new name.
#[derive(Debug, Clone)]
pub struct Opt {
    pub flags: Vec<&'static str>,
    pub help: Said,
    pub takes: Takes,
    pub metavar: &'static str,
    pub dest: Option<&'static str>,
    /// Whether -h shows it.
    pub brief: bool,
    /// What completes its value (`COMPLETERS` of the Python's cli).
    pub complete: Option<&'static str>,
    pub section: &'static str,
    pub aliases: Vec<&'static str>,
    pub renamed: Vec<&'static str>,
    /// The value where neither the command line nor the cluster's own default sets one; an
    /// option without it takes no default from the cluster.
    pub fallback: Option<Value>,
}

impl Opt {
    pub fn new(flags: &[&'static str], help: impl Into<Said>) -> Self {
        Opt {
            flags: flags.to_vec(),
            help: help.into(),
            takes: Takes::Nothing,
            metavar: "",
            dest: None,
            brief: false,
            complete: None,
            section: "Options",
            aliases: Vec::new(),
            renamed: Vec::new(),
            fallback: None,
        }
    }

    /// An option with a value, shown by the metavar.
    pub fn valued(flags: &[&'static str], metavar: &'static str, help: impl Into<Said>) -> Self {
        Opt {
            takes: Takes::Value(Taken::default()),
            metavar,
            ..Opt::new(flags, help)
        }
    }

    /// An option with a --no- form.
    pub fn switch(flags: &[&'static str], default: bool, help: impl Into<Said>) -> Self {
        Opt {
            takes: Takes::Switch { default },
            ..Opt::new(flags, help)
        }
    }

    /// An option that stands for a value of the option `dest`.
    pub fn constant(
        flags: &[&'static str],
        dest: &'static str,
        value: &'static str,
        help: impl Into<Said>,
    ) -> Self {
        Opt {
            takes: Takes::Constant(value),
            dest: Some(dest),
            ..Opt::new(flags, help)
        }
    }

    /// An argument without a dash, kept under its name.
    pub fn positional(
        name: &'static str,
        metavar: &'static str,
        required: bool,
        help: impl Into<Said>,
    ) -> Self {
        Opt {
            takes: Takes::Positional { required },
            metavar,
            ..Opt::new(&[name], help)
        }
    }

    #[must_use]
    pub fn choices(mut self, choices: &'static [&'static str]) -> Self {
        if let Takes::Value(taken) = &mut self.takes {
            taken.choices = choices;
        }
        self
    }

    /// The value must pass a check, or is refused as "invalid {name} value".
    #[must_use]
    pub fn checked(mut self, name: impl Into<String>, check: Check) -> Self {
        if let Takes::Value(taken) = &mut self.takes {
            taken.check = Some((name.into(), check));
        }
        self
    }

    #[must_use]
    pub fn fallback(self, value: impl Into<Value>) -> Self {
        Opt {
            fallback: Some(value.into()),
            ..self
        }
    }

    #[must_use]
    pub fn brief(self) -> Self {
        Opt {
            brief: true,
            ..self
        }
    }

    #[must_use]
    pub fn section(self, section: &'static str) -> Self {
        Opt { section, ..self }
    }

    #[must_use]
    pub fn completed(self, completer: &'static str) -> Self {
        Opt {
            complete: Some(completer),
            ..self
        }
    }

    #[must_use]
    pub fn renamed(self, old: &[&'static str]) -> Self {
        Opt {
            renamed: old.to_vec(),
            ..self
        }
    }

    // The shared vocabulary: an option more than one command takes is made here, so its flags
    // and meaning are the same in each (each command words its own help).

    /// Only what is yours (squeue's own --me).
    pub fn me(help: impl Into<Said>) -> Self {
        Opt::new(&["-m", "--me"], help).brief()
    }

    /// Everyone's or everything, instead of the default subset (as squeue -a).
    pub fn all(help: impl Into<Said>) -> Self {
        Opt::new(&["-a", "--all"], help).brief()
    }

    /// The user or users to look at.
    pub fn user(metavar: &'static str, help: impl Into<Said>) -> Self {
        Opt::valued(&["-u", "--user"], metavar, help)
            .completed("users")
            .brief()
    }

    /// The figures for scripts; it ignores the command's defaults variable.
    pub fn json(help: impl Into<Said>) -> Self {
        Opt::new(&["--json"], help).section("Output")
    }

    pub(crate) fn is_positional(&self) -> bool {
        matches!(self.takes, Takes::Positional { .. })
    }

    /// The first long flag, else the first.
    fn long(&self) -> &'static str {
        self.flags
            .iter()
            .find(|flag| flag.starts_with("--"))
            .or(self.flags.first())
            .copied()
            .unwrap_or_default()
    }

    /// The name its value goes by in [`Args`].
    pub(crate) fn name(&self) -> String {
        self.dest.map_or_else(
            || self.long().trim_start_matches('-').replace('-', "_"),
            str::to_owned,
        )
    }

    /// Every flag the command line takes for it: aliases, renamed ones and --no- forms.
    pub(crate) fn accepted(&self) -> Vec<String> {
        let mut found = Vec::new();
        for flag in self.flags.iter().chain(&self.aliases).chain(&self.renamed) {
            found.push((*flag).to_owned());
            if let (Takes::Switch { .. }, Some(name)) = (&self.takes, flag.strip_prefix("--")) {
                found.push(format!("--no-{name}"));
            }
        }
        found
    }

    /// Its flags and value as the help shows them.
    pub(crate) fn label(&self) -> String {
        let flags = self.flags.join(", ");
        match &self.takes {
            Takes::Positional { required: true } => self.metavar.to_owned(),
            Takes::Positional { required: false } => format!("[{}]", self.metavar),
            Takes::Switch { .. } => {
                format!("{flags}, --no-{}", self.long().trim_start_matches("--"))
            }
            Takes::Value(_) => format!("{flags} {}", self.metavar),
            Takes::Nothing | Takes::Constant(_) => flags,
        }
    }
}

/// The values of a command line by the options' names; one that nothing set is absent.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Args(pub(crate) IndexMap<String, Value>);

impl Args {
    /// Whether a flag was given or a switch is on.
    pub fn on(&self, name: &str) -> bool {
        self.0.get(name) == Some(&Value::On(true))
    }

    /// The text of a value; None where nothing set it.
    pub fn text(&self, name: &str) -> Option<&str> {
        match self.0.get(name) {
            Some(Value::Text(text)) => Some(text),
            _ => None,
        }
    }

    pub fn is_set(&self, name: &str) -> bool {
        self.0.contains_key(name)
    }

    /// Sets a value nothing set.
    pub fn or_set(&mut self, name: &str, value: impl Into<Value>) {
        self.0
            .entry(name.to_owned())
            .or_insert_with(|| value.into());
    }
}
