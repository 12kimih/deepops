//! The command line of a program nobody types at (a timer's, a deploy's), as Python's argparse
//! takes it: its parser, its usage, its help and its messages.
//!
//! A command people run is a [`crate::Command`] instead, whose help is ours.

mod help;
mod reading;

use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::output;
use ct_text::text::repr;
use indexmap::IndexMap;

use crate::option::{Check, Value};
use crate::parser::negative_number;
use reading::{Place, Reading};

/// How many words an argument takes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Count {
    /// A flag.
    None,
    One,
    /// A word, or its default (nargs="?").
    Optional,
}

/// One argument, an option or a positional one.
#[derive(Debug, Clone)]
pub struct Arg {
    flags: Vec<&'static str>,
    name: String,
    help: &'static str,
    metavar: Option<&'static str>,
    count: Count,
    choices: &'static [&'static str],
    check: Option<(&'static str, Check)>,
    default: Option<&'static str>,
    required: bool,
}

impl Arg {
    fn new(flags: &[&'static str], name: String, count: Count) -> Self {
        Arg {
            flags: flags.to_vec(),
            name,
            help: "",
            metavar: None,
            count,
            choices: &[],
            check: None,
            default: None,
            required: false,
        }
    }

    /// An option with a value: `--config PATH`.
    pub fn option(flags: &[&'static str]) -> Self {
        let long = flags
            .iter()
            .find(|flag| flag.starts_with("--"))
            .or(flags.first())
            .copied()
            .unwrap_or_default();
        Arg::new(
            flags,
            long.trim_start_matches('-').replace('-', "_"),
            Count::One,
        )
    }

    /// An option without one, off until it is given.
    pub fn flag(flags: &[&'static str]) -> Self {
        Arg {
            count: Count::None,
            ..Arg::option(flags)
        }
    }

    /// A word that must be there.
    pub fn word(name: &'static str) -> Self {
        Arg {
            required: true,
            ..Arg::new(&[], name.to_owned(), Count::One)
        }
    }

    /// A word that may be left out for its default.
    pub fn word_or(name: &'static str, default: &'static str) -> Self {
        Arg {
            default: Some(default),
            ..Arg::new(&[], name.to_owned(), Count::Optional)
        }
    }

    #[must_use]
    pub fn help(self, help: &'static str) -> Self {
        Arg { help, ..self }
    }

    #[must_use]
    pub fn metavar(self, metavar: &'static str) -> Self {
        Arg {
            metavar: Some(metavar),
            ..self
        }
    }

    #[must_use]
    pub fn choices(self, choices: &'static [&'static str]) -> Self {
        Arg { choices, ..self }
    }

    /// The value must pass a check, or is refused as "invalid {name} value".
    #[must_use]
    pub fn checked(self, name: &'static str, check: Check) -> Self {
        Arg {
            check: Some((name, check)),
            ..self
        }
    }

    #[must_use]
    pub fn default(self, default: &'static str) -> Self {
        Arg {
            default: Some(default),
            ..self
        }
    }

    #[must_use]
    pub fn required(self) -> Self {
        Arg {
            required: true,
            ..self
        }
    }

    /// The name its value is kept under, where not that of its long flag.
    #[must_use]
    pub fn named(self, name: &str) -> Self {
        Arg {
            name: name.to_owned(),
            ..self
        }
    }

    /// Its value in a usage: the metavar, its choices, or its name (an option's in capitals).
    fn shown(&self) -> String {
        match self.metavar {
            Some(metavar) => metavar.to_owned(),
            None if !self.choices.is_empty() => format!("{{{}}}", self.choices.join(",")),
            None if self.flags.is_empty() => self.name.clone(),
            None => self.name.to_uppercase(),
        }
    }

    /// What a message calls it.
    fn title(&self) -> String {
        if self.flags.is_empty() {
            self.metavar.unwrap_or(&self.name).to_owned()
        } else {
            self.flags.join("/")
        }
    }

    fn in_usage(&self) -> String {
        let first = self.flags.first().copied().unwrap_or_default();
        let whole = match (self.count, first) {
            (Count::Optional, "") => return format!("[{}]", self.shown()),
            (_, "") => return self.shown(),
            (Count::None, first) => first.to_owned(),
            (_, first) => format!("{first} {}", self.shown()),
        };
        if self.required {
            whole
        } else {
            format!("[{whole}]")
        }
    }

    /// Its flags and value at the head of its help.
    fn head(&self) -> String {
        if self.flags.is_empty() {
            return self.shown();
        }
        let one = |flag: &&str| {
            if self.count == Count::None {
                (*flag).to_owned()
            } else {
                format!("{flag} {}", self.shown())
            }
        };
        self.flags.iter().map(one).collect::<Vec<_>>().join(", ")
    }

    fn check(&self, value: &str) -> Result<(), String> {
        if let Some((name, _)) = self.check.filter(|(_, check)| !check(value)) {
            return Err(format!(
                "argument {}: invalid {name} value: {}",
                self.title(),
                repr(value)
            ));
        }
        if self.choices.is_empty() || self.choices.contains(&value) {
            return Ok(());
        }
        let choices: Vec<String> = self.choices.iter().map(|choice| repr(choice)).collect();
        Err(format!(
            "argument {}: invalid choice: {} (choose from {})",
            self.title(),
            repr(value),
            choices.join(", ")
        ))
    }
}

/// The values of a command line by their names. A value nothing set, not even a default, is
/// absent.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Given(IndexMap<String, Value>);

impl Given {
    pub fn on(&self, name: &str) -> bool {
        self.0.get(name) == Some(&Value::On(true))
    }

    pub fn text(&self, name: &str) -> Option<&str> {
        match self.0.get(name) {
            Some(Value::Text(text)) => Some(text),
            _ => None,
        }
    }

    /// Every name with its value.
    pub fn iter(&self) -> impl Iterator<Item = (&str, &Value)> {
        self.0.iter().map(|(name, value)| (name.as_str(), value))
    }
}

/// A subcommand: its word, its help and its own command line.
pub type Sub = (&'static str, &'static str, Parser);

/// An option a word names, None for one nobody knows, with the flag it goes by and the value
/// attached to it.
type Named<'p> = (Option<&'p Arg>, String, Option<String>);

/// A program's command line, or that of one of its subcommands.
#[derive(Debug, Clone)]
pub struct Parser {
    name: String,
    description: &'static str,
    args: Vec<Arg>,
    /// Options of which only one may be given, by their names.
    exclusive: Vec<&'static str>,
    /// The name the subcommand is kept under, and each with its help.
    subcommands: Option<(&'static str, Vec<Sub>)>,
}

/// Why a parse ended before its values.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Ended {
    /// The help was asked for: this text.
    Help(String),
    /// A mistake: the usage and what is wrong.
    Wrong(String),
}

/// What stands for a word in the matching of positional arguments.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Option,
    Argument,
    End,
}

impl Parser {
    pub fn new(name: &str, description: &'static str, args: Vec<Arg>) -> Self {
        let help = Arg::flag(&["-h", "--help"]).help("show this help message and exit");
        let args = [help].into_iter().chain(args).collect();
        Parser {
            name: name.to_owned(),
            description,
            args,
            exclusive: Vec::new(),
            subcommands: None,
        }
    }

    /// Only one of these options may be given.
    #[must_use]
    pub fn exclusive(self, names: &[&'static str]) -> Self {
        Parser {
            exclusive: names.to_vec(),
            ..self
        }
    }

    /// The subcommands, one of which must be given; its word is kept under the name.
    #[must_use]
    pub fn subcommands(mut self, name: &'static str, subs: Vec<Sub>) -> Self {
        let named = |(word, help, sub): Sub| {
            (
                word,
                help,
                Parser {
                    name: format!("{} {word}", self.name),
                    ..sub
                },
            )
        };
        let subs = subs.into_iter().map(named).collect();
        self.subcommands = Some((name, subs));
        self
    }

    /// The values of the words; a help or a mistake is said, and ends the program.
    pub fn parse(&self, words: &[String]) -> Result<Given, Failure> {
        self.values(words).or_else(|ended| match ended {
            Ended::Help(text) => output::write(&text).and(Err(Failure::Exit(OK))),
            Ended::Wrong(why) => {
                output::say(&why);
                Err(Failure::Exit(CANNOT_RUN))
            }
        })
    }

    /// The same, with nothing said.
    pub fn values(&self, words: &[String]) -> Result<Given, Ended> {
        let mut given = Given::default();
        let extras = self.read(words, &mut given)?;
        if extras.is_empty() {
            Ok(given)
        } else {
            Err(self.wrong(&format!("unrecognized arguments: {}", extras.join(" "))))
        }
    }

    /// Ends the program with its usage and a mistake of its own finding (`parser.error`).
    pub fn refuse(&self, why: &str) -> Failure {
        output::say(&format!("{}{}: error: {why}", self.usage(), self.name));
        Failure::Exit(CANNOT_RUN)
    }

    fn wrong(&self, why: &str) -> Ended {
        Ended::Wrong(format!("{}{}: error: {why}", self.usage(), self.name))
    }

    /// The option a word names, with the value attached to it: by its flag, by a beginning no
    /// other long flag has, or by a short flag its value stands against.
    fn option(&self, word: &str) -> Result<Option<Named<'_>>, Ended> {
        if !word.starts_with('-') || word == "-" {
            return Ok(None);
        }
        let by_flag = |flag: &str| self.args.iter().find(|arg| arg.flags.contains(&flag));
        if let Some(arg) = by_flag(word) {
            return Ok(Some((Some(arg), word.to_owned(), None)));
        }
        let (flag, value) = word
            .split_once('=')
            .map_or((word, None), |(flag, value)| (flag, Some(value.to_owned())));
        if let (Some(arg), Some(_)) = (by_flag(flag), &value) {
            return Ok(Some((Some(arg), flag.to_owned(), value)));
        }
        let mut found: Vec<(&Arg, &str, Option<String>)> = Vec::new();
        for (arg, own) in self
            .args
            .iter()
            .flat_map(|arg| arg.flags.iter().map(move |own| (arg, *own)))
        {
            if word.starts_with("--") {
                if own.starts_with(flag) {
                    found.push((arg, own, value.clone()));
                }
            } else if word
                .char_indices()
                .nth(2)
                .is_some_and(|(at, _)| word.get(..at) == Some(own))
            {
                found.push((arg, own, word.get(own.len()..).map(str::to_owned)));
            } else if own.starts_with(word) {
                found.push((arg, own, None));
            }
        }
        match found.as_slice() {
            [] if negative_number(word) || word.contains(' ') => Ok(None),
            [] => Ok(Some((None, word.to_owned(), None))),
            [(arg, own, value)] => Ok(Some((Some(*arg), (*own).to_owned(), value.clone()))),
            several => {
                let names: Vec<&str> = several.iter().map(|(_, own, _)| *own).collect();
                Err(self.wrong(&format!(
                    "ambiguous option: {word} could match {}",
                    names.join(", ")
                )))
            }
        }
    }

    /// Reads the words into the values; the words nobody took.
    fn read(&self, words: &[String], given: &mut Given) -> Result<Vec<String>, Ended> {
        for arg in &self.args {
            let default = if arg.count == Count::None {
                Some(Value::On(false))
            } else {
                arg.default.map(Value::from)
            };
            if let Some(default) = default.filter(|_| arg.name != "help") {
                given.0.entry(arg.name.clone()).or_insert(default);
            }
        }
        let mut options = Vec::with_capacity(words.len());
        let mut kinds = Vec::with_capacity(words.len());
        for word in words {
            let ended = kinds.contains(&Kind::End);
            let option = if ended || word == "--" {
                None
            } else {
                self.option(word)?
            };
            kinds.push(match option {
                Some(_) => Kind::Option,
                None if word == "--" && !ended => Kind::End,
                None => Kind::Argument,
            });
            options.push(option);
        }
        let mut reading = Reading {
            parser: self,
            words,
            kinds,
            options,
            seen: Vec::new(),
            extras: Vec::new(),
            left: self.places(),
        };
        let mut at = 0;
        while let Some(next) =
            (at..words.len()).find(|&i| reading.kinds.get(i) == Some(&Kind::Option))
        {
            if at != next {
                let taken = reading.take_places(at, given)?;
                if taken > at {
                    at = taken;
                    continue;
                }
                reading
                    .extras
                    .extend(words.get(at..next).unwrap_or_default().iter().cloned());
            }
            at = reading.take_option(next, given)?;
        }
        let end = reading.take_places(at, given)?;
        reading
            .extras
            .extend(words.get(end..).unwrap_or_default().iter().cloned());
        let needed = self
            .args
            .iter()
            .filter(|arg| arg.required && !reading.seen.contains(&arg.name))
            .map(Arg::title);
        let sub = self
            .subcommands
            .iter()
            .map(|(name, _)| (*name).to_owned())
            .filter(|name| !reading.seen.contains(name));
        let missing: Vec<String> = needed.chain(sub).collect();
        if missing.is_empty() {
            return Ok(reading.extras);
        }
        Err(self.wrong(&format!(
            "the following arguments are required: {}",
            missing.join(", ")
        )))
    }

    fn places(&self) -> Vec<Place<'_>> {
        let words = self
            .args
            .iter()
            .filter(|arg| arg.flags.is_empty())
            .map(Place::Word);
        words
            .chain(self.subcommands.iter().map(|_| Place::Subcommand))
            .collect()
    }
}
