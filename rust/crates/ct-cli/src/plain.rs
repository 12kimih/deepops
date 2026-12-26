//! The command line of a program nobody types at (a timer's, a deploy's), as Python's argparse
//! takes it: its parser, its usage, its help and its messages.
//!
//! A command people run is a [`crate::Command`] instead, whose help is ours.

use ct_sys::exits::{CANNOT_RUN, Failure, OK};
use ct_sys::output;
use ct_term::live::terminal_size;
use ct_text::text::{lstrip, repr, words as split_words};
use indexmap::IndexMap;

use crate::option::{Check, Value};
use crate::parser::{negative_number, wrapped_usage};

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

    /// The words of the usage after the program's name: options, then arguments.
    fn usage_parts(&self) -> (Vec<String>, Vec<String>) {
        let (options, places): (Vec<&Arg>, Vec<&Arg>) =
            self.args.iter().partition(|arg| !arg.flags.is_empty());
        let mut shown = Vec::new();
        let grouped: Vec<&Arg> = options
            .iter()
            .copied()
            .filter(|arg| self.exclusive.contains(&arg.name.as_str()))
            .collect();
        for arg in options {
            match grouped.iter().position(|own| own.name == arg.name) {
                // One in no brackets may be broken from its value.
                None if arg.required => shown.extend(arg.in_usage().split(' ').map(str::to_owned)),
                None => shown.push(arg.in_usage()),
                // argparse breaks no line inside a pair of brackets.
                Some(0) => {
                    let inside: Vec<String> = grouped
                        .iter()
                        .map(|arg| {
                            arg.in_usage()
                                .trim_start_matches('[')
                                .trim_end_matches(']')
                                .to_owned()
                        })
                        .collect();
                    shown.push(format!("[{}]", inside.join(" | ")));
                }
                Some(_) => {}
            }
        }
        let mut places: Vec<String> = places.into_iter().map(Arg::in_usage).collect();
        places.extend(self.subcommand_words().map(|words| format!("{words} ...")));
        (shown, places)
    }

    fn subcommand_words(&self) -> Option<String> {
        let (_, subs) = self.subcommands.as_ref()?;
        Some(format!(
            "{{{}}}",
            subs.iter()
                .map(|(word, ..)| *word)
                .collect::<Vec<_>>()
                .join(",")
        ))
    }

    fn usage(&self) -> String {
        let (options, places) = self.usage_parts();
        wrapped_usage(&self.name, &options, &places)
    }

    fn help(&self) -> String {
        let wide = terminal_size((80, 24)).0.saturating_sub(2);
        let mut entries: [Vec<(usize, String, &str)>; 2] = [Vec::new(), Vec::new()];
        for arg in &self.args {
            let [places, options] = &mut entries;
            if arg.flags.is_empty() {
                places
            } else {
                options
            }
            .push((2, arg.head(), arg.help));
        }
        if let (Some(words), Some((_, subs))) = (self.subcommand_words(), &self.subcommands) {
            let [places, _] = &mut entries;
            places.push((2, words, ""));
            places.extend(
                // One without a help is named above, among the choices, alone.
                subs.iter()
                    .filter(|(_, help, _)| !help.is_empty())
                    .map(|(word, help, _)| (4, (*word).to_owned(), *help)),
            );
        }
        let longest = entries
            .iter()
            .flatten()
            .map(|(indent, head, _)| indent + head.chars().count())
            .max()
            .unwrap_or(0);
        let position = (longest + 2).min(24.min(wide.saturating_sub(20).max(4)));
        let mut out = format!("{}\n", self.usage());
        if !self.description.is_empty() {
            out.push_str(&(filled(self.description, wide.max(11)).join("\n") + "\n\n"));
        }
        for (title, entries) in ["positional arguments:", "optional arguments:"]
            .into_iter()
            .zip(&entries)
        {
            if entries.is_empty() {
                continue;
            }
            out.extend([title, "\n"]);
            for (indent, head, help) in entries {
                out.push_str(&entry(*indent, head, help, position, wide));
            }
            out.push('\n');
        }
        format!("{}\n", out.trim_end_matches('\n'))
    }
}

/// One argument of a help, its text beside its head or, past a long one, under it.
fn entry(indent: usize, head: &str, help: &str, position: usize, wide: usize) -> String {
    let own = " ".repeat(indent);
    if ct_text::text::strip(help).is_empty() {
        return format!("{own}{head}\n");
    }
    let room = position.saturating_sub(indent + 2);
    let mut lines = filled(help, wide.saturating_sub(position).max(11)).into_iter();
    let first = lines.next().unwrap_or_default();
    let mut out = if head.chars().count() <= room {
        format!("{own}{head:<room$}  {first}\n")
    } else {
        format!("{own}{head}\n{}{first}\n", " ".repeat(position))
    };
    for line in lines {
        out.extend([" ".repeat(position), line, "\n".to_owned()]);
    }
    out
}

/// The pieces of a word `textwrap` may break it into: after a hyphen between two parts that
/// each have two characters or more, a letter next to the hyphen and one second after it.
fn hyphenated(word: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut start = 0;
    let letters: Vec<(usize, char)> = word.char_indices().collect();
    let letter = |i: Option<usize>| {
        i.and_then(|i| letters.get(i))
            .is_some_and(|&(_, c)| c.is_alphabetic() || c == '_')
    };
    let word_char = |i: Option<usize>| {
        i.and_then(|i| letters.get(i))
            .is_some_and(|&(_, c)| c.is_alphanumeric() || c == '_')
    };
    for (i, &(at, c)) in letters.iter().enumerate() {
        let before = letter(i.checked_sub(1))
            && word_char(i.checked_sub(2))
            && letters
                .get(i.saturating_sub(2))
                .is_some_and(|&(at, _)| at >= start);
        if c == '-' && before && word_char(Some(i + 1)) && letter(Some(i + 2)) {
            found.extend(word.get(start..=at));
            start = at + 1;
        }
    }
    found.extend(word.get(start..));
    found
}

/// `textwrap.wrap` of a text whose white space is one space each.
fn filled(text: &str, wide: usize) -> Vec<String> {
    let mut lines = Vec::new();
    let mut line = String::new();
    for word in split_words(text) {
        for (i, piece) in hyphenated(word).into_iter().enumerate() {
            let space = if i == 0 && !line.is_empty() { " " } else { "" };
            let mut piece = piece;
            if line.chars().count() + space.len() + piece.chars().count() <= wide {
                line.push_str(space);
                line.push_str(piece);
                continue;
            }
            // A word longer than a line is cut where the line ends.
            while piece.chars().count() > wide {
                let space = if line.is_empty() { "" } else { space };
                let room = wide.saturating_sub(line.chars().count() + space.len());
                let cut = piece
                    .char_indices()
                    .nth(room)
                    .map_or(piece.len(), |(at, _)| at);
                let (head, tail) = piece.split_at(cut);
                if !head.is_empty() {
                    line.push_str(space);
                    line.push_str(head);
                }
                lines.push(std::mem::take(&mut line));
                piece = tail;
            }
            if !line.is_empty() {
                lines.push(std::mem::take(&mut line));
            }
            line.push_str(lstrip(piece));
        }
    }
    if !line.is_empty() {
        lines.push(line);
    }
    lines
}

/// An argument without a flag still to be found.
#[derive(Clone, Copy)]
enum Place<'p> {
    Word(&'p Arg),
    Subcommand,
}

struct Reading<'p> {
    parser: &'p Parser,
    words: &'p [String],
    kinds: Vec<Kind>,
    options: Vec<Option<Named<'p>>>,
    /// The names of the arguments met.
    seen: Vec<String>,
    extras: Vec<String>,
    left: Vec<Place<'p>>,
}

/// How many words each place takes from here on, the first as many as leave enough for the
/// rest; None where they do not fit.
fn fit(places: &[Place<'_>], kinds: &[Kind]) -> Option<Vec<usize>> {
    let Some((place, rest)) = places.split_first() else {
        return Some(Vec::new());
    };
    let ends = |from: usize| {
        kinds
            .iter()
            .skip(from)
            .take_while(|kind| **kind == Kind::End)
            .count()
    };
    let lead = ends(0);
    let argument = kinds.get(lead) == Some(&Kind::Argument);
    let with = lead + 1 + ends(lead + 1);
    let lengths = match place {
        Place::Subcommand if argument => vec![kinds.len()],
        Place::Word(_) if argument => (lead + 1..=with).rev().collect(),
        _ => Vec::new(),
    };
    let without = match place {
        Place::Word(arg) if arg.count == Count::Optional => (0..=lead).rev().collect(),
        _ => Vec::new(),
    };
    lengths.into_iter().chain(without).find_map(|length| {
        let others = fit(rest, kinds.get(length..).unwrap_or_default())?;
        Some([length].into_iter().chain(others).collect())
    })
}

impl Reading<'_> {
    /// Gives as many places as fit the words that stand here; the place after them.
    fn take_places(&mut self, start: usize, given: &mut Given) -> Result<usize, Ended> {
        let here = self.kinds.get(start..).unwrap_or_default();
        let found = (1..=self.left.len())
            .rev()
            .find_map(|n| fit(self.left.get(..n)?, here));
        let lengths = found.unwrap_or_default();
        let mut at = start;
        for (place, length) in self
            .left
            .drain(..lengths.len())
            .collect::<Vec<_>>()
            .into_iter()
            .zip(lengths)
        {
            let mut own: Vec<String> = self.words.get(at..at + length).unwrap_or_default().to_vec();
            at += length;
            match place {
                Place::Word(arg) => {
                    // A second "--" is a word like another (PORTING.md, Known differences).
                    let end = own.iter().position(|word| word == "--");
                    if let Some(end) = end.filter(|_| own.len() > 1 || arg.count == Count::Optional)
                    {
                        own.remove(end);
                    }
                    self.seen.push(arg.name.clone());
                    if let Some(word) = own.first() {
                        arg.check(word).map_err(|why| self.parser.wrong(&why))?;
                        given.0.insert(arg.name.clone(), Value::Text(word.clone()));
                    }
                }
                Place::Subcommand => self.take_subcommand(&own, given)?,
            }
        }
        Ok(at)
    }

    fn take_subcommand(&mut self, words: &[String], given: &mut Given) -> Result<(), Ended> {
        let Some(((name, subs), (word, rest))) =
            self.parser.subcommands.as_ref().zip(words.split_first())
        else {
            return Ok(());
        };
        self.seen.push((*name).to_owned());
        let Some((_, _, sub)) = subs.iter().find(|(own, ..)| own == word) else {
            let known: Vec<String> = subs.iter().map(|(own, ..)| repr(own)).collect();
            let why = format!(
                "argument {name}: invalid choice: {} (choose from {})",
                repr(word),
                known.join(", ")
            );
            return Err(self.parser.wrong(&why));
        };
        given
            .0
            .insert((*name).to_owned(), Value::Text(word.clone()));
        // What the subcommand's own command line says of a name goes over what stands before it,
        // that it was not given too.
        let mut own = Given::default();
        self.extras.extend(sub.read(rest, &mut own)?);
        for arg in &sub.args {
            given.0.shift_remove(&arg.name);
        }
        given.0.extend(own.0);
        Ok(())
    }

    fn take_option(&mut self, start: usize, given: &mut Given) -> Result<usize, Ended> {
        let Some(Some((found, flag, attached))) = self.options.get(start).cloned() else {
            return Ok(start + 1);
        };
        let Some(mut arg) = found else {
            self.extras.push(flag);
            return Ok(start + 1);
        };
        let (mut flag, mut attached) = (flag, attached);
        let wrong = |arg: &Arg, why: &str| {
            self.parser
                .wrong(&format!("argument {}: {why}", arg.title()))
        };
        let mut taken: Vec<(&Arg, Option<String>)> = Vec::new();
        let end = loop {
            match attached {
                Some(value) if arg.count != Count::None => {
                    taken.push((arg, Some(value)));
                    break start + 1;
                }
                Some(more) => {
                    let ignored =
                        || wrong(arg, &format!("ignored explicit argument {}", repr(&more)));
                    let next = more
                        .chars()
                        .next()
                        .filter(|_| !flag.starts_with("--"))
                        .ok_or_else(ignored)?;
                    let next_flag = format!("-{next}");
                    let next_arg = self
                        .parser
                        .args
                        .iter()
                        .find(|arg| arg.flags.contains(&next_flag.as_str()))
                        .ok_or_else(ignored)?;
                    taken.push((arg, None));
                    let rest: String = more.chars().skip(1).collect();
                    (arg, flag, attached) = (
                        next_arg,
                        next_flag,
                        Some(rest).filter(|rest| !rest.is_empty()),
                    );
                }
                None if arg.count == Count::None => {
                    taken.push((arg, None));
                    break start + 1;
                }
                None if self.kinds.get(start + 1) == Some(&Kind::Argument) => {
                    taken.push((arg, self.words.get(start + 1).cloned()));
                    break start + 2;
                }
                None => return Err(wrong(arg, "expected one argument")),
            }
        };
        for (arg, value) in taken {
            if arg.name == "help" {
                return Err(Ended::Help(self.parser.help()));
            }
            if let Some(value) = &value {
                arg.check(value).map_err(|why| self.parser.wrong(&why))?;
            }
            let exclusive = &self.parser.exclusive;
            if exclusive.contains(&arg.name.as_str()) {
                let other = |other: &&Arg| {
                    other.name != arg.name
                        && exclusive.contains(&other.name.as_str())
                        && self.seen.contains(&other.name)
                };
                if let Some(other) = self.parser.args.iter().find(other) {
                    return Err(self.parser.wrong(&format!(
                        "argument {}: not allowed with argument {}",
                        arg.title(),
                        other.title()
                    )));
                }
            }
            self.seen.push(arg.name.clone());
            given
                .0
                .insert(arg.name.clone(), value.map_or(Value::On(true), Value::Text));
        }
        Ok(end)
    }
}
