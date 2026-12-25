//! The parsing of a command line, as Python 3.9's argparse does it, with its messages.

use ct_term::live::terminal_size;
use ct_text::text::{all_digits, repr};

use crate::option::{Args, Opt, Takes, Value};

/// Why a command line was refused.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{0}")]
pub(crate) struct Refused(pub(crate) String);

/// What a word of the command line is.
enum Word {
    /// An option with the flag it was given by, and the value attached to it.
    Option(Option<usize>, String, Option<String>),
    Argument,
    /// The --, after which every word is an argument.
    End,
}

struct Parser<'a> {
    options: &'a [Opt],
    words: &'a [String],
    kinds: Vec<Word>,
    args: Args,
    extras: Vec<String>,
}

fn with_flag(options: &[Opt], flag: &str) -> Option<usize> {
    options.iter().position(|option| {
        !option.is_positional() && option.accepted().iter().any(|own| own == flag)
    })
}

pub(crate) fn negative_number(word: &str) -> bool {
    let Some(number) = word.strip_prefix('-') else {
        return false;
    };
    let fraction = number
        .split_once('.')
        .is_some_and(|(whole, part)| (whole.is_empty() || all_digits(whole)) && all_digits(part));
    all_digits(number) || fraction
}

fn kind_of(options: &[Opt], word: &str) -> Word {
    if !word.starts_with('-') || word == "-" {
        return Word::Argument;
    }
    if let Some(option) = with_flag(options, word) {
        return Word::Option(Some(option), word.to_owned(), None);
    }
    if let Some((flag, value)) = word.split_once('=')
        && let Some(option) = with_flag(options, flag)
    {
        return Word::Option(Some(option), flag.to_owned(), Some(value.to_owned()));
    }
    if !word.starts_with("--")
        && let Some((end, _)) = word.char_indices().nth(2)
    {
        let (flag, value) = word.split_at(end);
        if let Some(option) = with_flag(options, flag) {
            return Word::Option(Some(option), flag.to_owned(), Some(value.to_owned()));
        }
    }
    if negative_number(word) || word.contains(' ') {
        Word::Argument
    } else {
        Word::Option(None, word.to_owned(), None)
    }
}

/// The values of the words, or why they are refused.
pub(crate) fn parse(options: &[Opt], words: &[String]) -> Result<Args, Refused> {
    let mut kinds = Vec::with_capacity(words.len());
    let mut ended = false;
    for word in words {
        kinds.push(match word.as_str() {
            _ if ended => Word::Argument,
            "--" => {
                ended = true;
                Word::End
            }
            word => kind_of(options, word),
        });
    }
    let mut parser = Parser {
        options,
        words,
        kinds,
        args: Args::default(),
        extras: Vec::new(),
    };
    parser.set_defaults();
    parser.walk()?;
    if parser.extras.is_empty() {
        return Ok(parser.args);
    }
    Err(Refused(format!(
        "unrecognized arguments: {}",
        parser.extras.join(" ")
    )))
}

impl Parser<'_> {
    fn set_defaults(&mut self) {
        for option in self
            .options
            .iter()
            .filter(|option| option.fallback.is_none())
        {
            match &option.takes {
                Takes::Nothing => self.args.or_set(&option.name(), false),
                Takes::Switch { default } => self.args.or_set(&option.name(), *default),
                Takes::Value(taken) => {
                    if let Some(default) = taken.default {
                        self.args.or_set(&option.name(), default);
                    }
                }
                Takes::Constant(_) | Takes::Positional { .. } => {}
            }
        }
    }

    fn is_option(&self, at: usize) -> bool {
        matches!(self.kinds.get(at), Some(Word::Option(..)))
    }

    fn walk(&mut self) -> Result<(), Refused> {
        let mut positionals: Vec<usize> = self
            .options
            .iter()
            .enumerate()
            .filter(|(_, option)| option.is_positional())
            .map(|(i, _)| i)
            .collect();
        let mut at = 0;
        while let Some(next) = (at..self.words.len()).find(|&i| self.is_option(i)) {
            if at != next {
                let taken = self.take_positionals(&mut positionals, at);
                if taken > at {
                    at = taken;
                    continue;
                }
                self.extras
                    .extend(self.words.get(at..next).unwrap_or_default().iter().cloned());
            }
            at = self.take_option(next)?;
        }
        let end = self.take_positionals(&mut positionals, at);
        self.extras
            .extend(self.words.get(end..).unwrap_or_default().iter().cloned());
        Ok(())
    }

    /// Gives each argument left its word, as many as stand here. All are taken at the first
    /// words that are no option, one without a word too: argparse's rule for optional ones.
    fn take_positionals(&mut self, left: &mut Vec<usize>, start: usize) -> usize {
        let mut at = start;
        for option in left.drain(..) {
            let ends = |parser: &Self, mut at: usize| {
                while matches!(parser.kinds.get(at), Some(Word::End)) {
                    at += 1;
                }
                at
            };
            at = ends(self, at);
            if matches!(self.kinds.get(at), Some(Word::Argument)) {
                if let (Some(option), Some(word)) = (self.options.get(option), self.words.get(at)) {
                    self.args.0.insert(option.name(), Value::Text(word.clone()));
                }
                at = ends(self, at + 1);
            }
        }
        at
    }

    /// Takes the option at a place, with its value or the flags run together with it (-aW);
    /// the place after it.
    fn take_option(&mut self, start: usize) -> Result<usize, Refused> {
        let Some(Word::Option(found, flag, attached)) = self.kinds.get(start) else {
            return Ok(start + 1);
        };
        let (mut flag, mut attached) = (flag.clone(), attached.clone());
        let Some(mut option) = found.and_then(|i| self.options.get(i)) else {
            self.extras.push(flag);
            return Ok(start + 1);
        };
        let refuse = |option: &Opt, why: String| {
            Refused(format!("argument {}: {why}", option.accepted().join("/")))
        };
        // Read whole before any is taken: a mistake at the end refuses the first too.
        let mut taken: Vec<(&Opt, String, Option<String>)> = Vec::new();
        let end = loop {
            let valued = matches!(option.takes, Takes::Value(_));
            match attached {
                Some(value) if valued => {
                    taken.push((option, flag, Some(value)));
                    break start + 1;
                }
                Some(more) => {
                    let ignored =
                        || refuse(option, format!("ignored explicit argument {}", repr(&more)));
                    let next = more
                        .chars()
                        .next()
                        .filter(|_| !flag.starts_with("--"))
                        .ok_or_else(ignored)?;
                    let next_flag = format!("-{next}");
                    let next_option = with_flag(self.options, &next_flag)
                        .and_then(|i| self.options.get(i))
                        .ok_or_else(ignored)?;
                    taken.push((option, flag, None));
                    let rest: String = more.chars().skip(1).collect();
                    (option, flag, attached) = (
                        next_option,
                        next_flag,
                        Some(rest).filter(|rest| !rest.is_empty()),
                    );
                }
                None if valued => {
                    if !matches!(self.kinds.get(start + 1), Some(Word::Argument)) {
                        return Err(refuse(option, "expected one argument".to_owned()));
                    }
                    taken.push((option, flag, self.words.get(start + 1).cloned()));
                    break start + 2;
                }
                None => {
                    taken.push((option, flag, None));
                    break start + 1;
                }
            }
        };
        for (option, flag, value) in taken {
            let value = match (&option.takes, value) {
                (Takes::Value(limits), Some(value)) => {
                    if let Some((name, _)) =
                        limits.check.as_ref().filter(|(_, check)| !check(&value))
                    {
                        return Err(refuse(
                            option,
                            format!("invalid {name} value: {}", repr(&value)),
                        ));
                    }
                    if !limits.choices.is_empty() && !limits.choices.contains(&value.as_str()) {
                        let choices: Vec<String> =
                            limits.choices.iter().map(|choice| repr(choice)).collect();
                        let why = format!(
                            "invalid choice: {} (choose from {})",
                            repr(&value),
                            choices.join(", ")
                        );
                        return Err(refuse(option, why));
                    }
                    Value::Text(value)
                }
                (Takes::Switch { .. }, _) => Value::On(!flag.starts_with("--no-")),
                (Takes::Constant(value), _) => Value::Text((*value).to_owned()),
                _ => Value::On(true),
            };
            self.args.0.insert(option.name(), value);
        }
        Ok(end)
    }
}

/// The usage a refused command line is answered with, wrapped to the terminal.
pub(crate) fn usage(name: &str, options: &[Opt]) -> String {
    let part = |option: &Opt| match &option.takes {
        Takes::Positional { .. } => format!("[{}]", option.metavar),
        Takes::Switch { .. } => format!("[{}]", option.accepted().join(" | ")),
        Takes::Value(_) => format!(
            "[{} {}]",
            option.flags.first().unwrap_or(&""),
            option.metavar
        ),
        Takes::Nothing | Takes::Constant(_) => format!("[{}]", option.flags.first().unwrap_or(&"")),
    };
    let of = |positional: bool| -> Vec<String> {
        options
            .iter()
            .filter(|option| option.is_positional() == positional)
            .map(part)
            .collect()
    };
    wrapped_usage(name, &of(false), &of(true))
}

/// The usage of a program's name, its options and its arguments, on lines of the terminal's
/// width.
pub(crate) fn wrapped_usage(name: &str, flagged: &[String], positional: &[String]) -> String {
    const PREFIX: &str = "usage: ";
    let one_line: Vec<&str> = [name]
        .into_iter()
        .chain(flagged.iter().chain(positional).map(String::as_str))
        .collect();
    let one_line = one_line.join(" ");
    let wide = terminal_size((80, 24)).0.saturating_sub(2);
    if PREFIX.len() + one_line.chars().count() <= wide {
        return format!("{PREFIX}{one_line}\n");
    }
    // A long name stands on a line of its own, a short one before the first options.
    let beside = 4 * (PREFIX.len() + name.len()) <= 3 * wide;
    let indent = " ".repeat(PREFIX.len() + if beside { name.len() + 1 } else { 0 });
    let mut lines = Vec::new();
    if beside {
        let (first, rest) = if flagged.is_empty() {
            (positional, flagged)
        } else {
            (flagged, positional)
        };
        let named: Vec<String> = [name.to_owned()]
            .into_iter()
            .chain(first.iter().cloned())
            .collect();
        let mut wrapped = wrapped(&named, &indent, PREFIX.len() - 1, wide);
        if let Some(line) = wrapped.first_mut() {
            *line = line.trim_start().to_owned();
        }
        lines.extend(wrapped);
        lines.extend(self::wrapped(rest, &indent, indent.len() - 1, wide));
    } else {
        lines.push(name.to_owned());
        let together: Vec<String> = flagged.iter().chain(positional).cloned().collect();
        let all = wrapped(&together, &indent, indent.len() - 1, wide);
        if all.len() > 1 {
            lines.extend(wrapped(flagged, &indent, indent.len() - 1, wide));
            lines.extend(wrapped(positional, &indent, indent.len() - 1, wide));
        } else {
            lines.extend(all);
        }
    }
    format!("{PREFIX}{}\n", lines.join("\n"))
}

/// The parts on as many lines as they need, the first one begun with so many columns taken.
fn wrapped(parts: &[String], indent: &str, begun: usize, wide: usize) -> Vec<String> {
    let mut lines = Vec::new();
    let mut line: Vec<&str> = Vec::new();
    let mut length = begun;
    for part in parts {
        let own = part.chars().count();
        if length + 1 + own > wide && !line.is_empty() {
            lines.push(format!("{indent}{}", line.join(" ")));
            line.clear();
            length = indent.len() - 1;
        }
        line.push(part);
        length += own + 1;
    }
    if !line.is_empty() {
        lines.push(format!("{indent}{}", line.join(" ")));
    }
    lines
}
