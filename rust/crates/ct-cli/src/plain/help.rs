//! The usage and the help of a program's command line, in argparse's form.

use ct_term::live::terminal_size;
use ct_text::text::{lstrip, words as split_words};

use super::{Arg, Parser};
use crate::parser::wrapped_usage;

impl Parser {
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

    pub(super) fn usage(&self) -> String {
        let (options, places) = self.usage_parts();
        wrapped_usage(&self.name, &options, &places)
    }

    pub(super) fn help(&self) -> String {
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
