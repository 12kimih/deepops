//! The words of a command line given to the arguments they are for.

use ct_text::text::repr;

use super::{Arg, Count, Ended, Given, Kind, Named, Parser};
use crate::option::Value;

/// An argument without a flag still to be found.
#[derive(Clone, Copy)]
pub(super) enum Place<'p> {
    Word(&'p Arg),
    Subcommand,
}

pub(super) struct Reading<'p> {
    pub(super) parser: &'p Parser,
    pub(super) words: &'p [String],
    pub(super) kinds: Vec<Kind>,
    pub(super) options: Vec<Option<Named<'p>>>,
    /// The names of the arguments met.
    pub(super) seen: Vec<String>,
    pub(super) extras: Vec<String>,
    pub(super) left: Vec<Place<'p>>,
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
    pub(super) fn take_places(&mut self, start: usize, given: &mut Given) -> Result<usize, Ended> {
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

    pub(super) fn take_option(&mut self, start: usize, given: &mut Given) -> Result<usize, Ended> {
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
