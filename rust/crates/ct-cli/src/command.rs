//! A command: its options, its help, its completion and what its command line settles.

use std::env;
use std::process::ExitCode;

use ct_site::Site;
use ct_sys::exits::{CANNOT_RUN, Failure, Judges, OK, note};
use ct_sys::output;
use ct_term::palette::{Flavour, Role};
use ct_term::theme::{Look, Style, Theme, When};
use ct_text::Json;
use ct_text::text::{repr, rstrip, shell_words};

use crate::option::{Args, Opt, Said, Taken, Takes, Value};
use crate::parser::{Refused, parse, usage};
use crate::run::run_main;
use crate::tables::COMPLETERS;

/// One command. Its notes are more paragraphs of --help.
#[derive(Debug)]
pub struct Command {
    pub name: &'static str,
    pub summary: Said,
    /// The same line in Korean, for the user docs and the Slack channel guides.
    pub summary_ko: Said,
    pub options: Vec<Opt>,
    /// The variable whose words are read as if typed before the arguments.
    pub env: Option<&'static str>,
    /// The option whose output scripts read, which ignores those words.
    pub machine: Option<&'static str>,
    pub notes: Vec<Said>,
    pub usage: String,
    /// The variable that names a flavour for this command alone, after `$CLUSTER_THEME`.
    pub theme_env: Option<&'static str>,
    /// Options this command does not take (another tool's), and what to use.
    pub refuse: Vec<(&'static str, &'static str)>,
    /// Whether its exit status 1 means at risk.
    pub judges: Judges,
    /// Settles options from others the command line gave (-a: everything) before the cluster's
    /// own defaults fill what is still unset.
    pub presets: Option<fn(&mut Args)>,
}

/// The options every command takes.
fn style() -> Vec<Opt> {
    let color = Taken {
        default: Some("auto"),
        choices: &["auto", "always", "never", "yes", "no", "force", "off"],
        check: None,
    };
    let flavour = "catppuccin flavour: mocha (default), macchiato, frappe, latte. $CLUSTER_THEME sets it for every cluster command";
    let all = [
        Opt::valued(&["--theme"], "FLAVOUR", flavour).completed("flavours"),
        Opt::new(&["--themes"], "list the flavours with a swatch"),
        Opt {
            takes: Takes::Value(color),
            ..Opt::valued(
                &["--color", "--colour"],
                "WHEN",
                "always, never or auto (default; $NO_COLOR is honoured)",
            )
            .completed("color")
        },
        Opt::constant(
            &["--no-color", "--no-colour"],
            "color",
            "never",
            "the same as --color never",
        ),
        Opt::new(&["--ascii"], "ASCII glyphs for terminals without UTF-8"),
        Opt::new(
            &["--wide"],
            "every column at full width, whatever the terminal fits",
        ),
    ];
    all.into_iter()
        .map(|option| option.section("Style"))
        .collect()
}

/// The options that end the command with a text; no help shows them.
fn hidden() -> [Opt; 3] {
    let shell = Taken {
        choices: &["bash"],
        ..Taken::default()
    };
    [
        Opt {
            dest: Some("_brief"),
            ..Opt::new(&["-h"], "")
        },
        Opt {
            dest: Some("_full"),
            ..Opt::new(&["--help"], "")
        },
        Opt {
            dest: Some("_completion"),
            takes: Takes::Value(shell),
            ..Opt::valued(&["--completion"], "SHELL", "")
        },
    ]
}

/// Which help is asked for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Help {
    Brief,
    Full,
}

impl Command {
    pub fn new(name: &'static str, summary: impl Into<Said>, options: Vec<Opt>) -> Self {
        Command {
            name,
            summary: summary.into(),
            summary_ko: Said::default(),
            options: options.into_iter().chain(style()).collect(),
            env: None,
            machine: None,
            notes: Vec::new(),
            usage: format!("{name} [OPTIONS]"),
            theme_env: None,
            refuse: Vec::new(),
            judges: Judges::No,
            presets: None,
        }
    }

    /// Every option the parser takes.
    fn accepted(&self) -> Vec<Opt> {
        self.options.iter().cloned().chain(hidden()).collect()
    }

    /// Says why the command line is refused, after the usage.
    fn refused(&self, why: &str) -> Failure {
        output::say(&format!(
            "{}{}: error: {why}",
            usage(self.name, &self.accepted()),
            self.name
        ));
        Failure::Exit(CANNOT_RUN)
    }

    /// The first option of another tool's among the words, with what to use. A long one matches
    /// with or without =VALUE, a short one also with its value attached.
    fn foreign(&self, words: &[String]) -> Option<(&str, &str)> {
        let given = |word: &str, flag: &str| {
            word == flag
                || word.strip_prefix(flag).is_some_and(|rest| {
                    rest.starts_with('=') || (flag.len() == 2 && !word.starts_with("--"))
                })
        };
        let own = words.iter().take_while(|word| *word != "--");
        let mut found =
            own.filter_map(|word| self.refuse.iter().find(|(flag, _)| given(word, flag)));
        found.next().copied()
    }

    /// Says the new name of each renamed option the words use, once each.
    fn say_renames(&self, words: &[String]) {
        let mut said = Vec::new();
        for word in words.iter().take_while(|word| *word != "--") {
            for option in &self.options {
                for &old in &option.renamed {
                    let used = word
                        .strip_prefix(old)
                        .is_some_and(|rest| rest.is_empty() || rest.starts_with('='));
                    if used && !said.contains(&old) {
                        said.push(old);
                        output::say(&format!(
                            "{}: {old} is now {}",
                            self.name,
                            option.flags.join(" / ")
                        ));
                    }
                }
            }
        }
    }

    /// The value where the command line says nothing, of each option that takes one from the
    /// cluster: the cluster's own (the site facts' `command_defaults`), else the option's. A value
    /// the option would refuse is said and left out.
    fn defaults(&self, site: &Site) -> Vec<(String, Value)> {
        let given = site.get("command_defaults").get(self.name);
        let mut found = Vec::new();
        for option in &self.options {
            let Some(fallback) = &option.fallback else {
                continue;
            };
            let name = option.name();
            let own = given.find(&name).and_then(|value| {
                let taken = match (&option.takes, value) {
                    (Takes::Switch { .. }, Json::Bool(on)) => Some(Value::On(*on)),
                    (Takes::Value(limits), Json::Str(text))
                        if limits.choices.is_empty() || limits.choices.contains(&text.as_str()) =>
                    {
                        Some(Value::Text(text.clone()))
                    }
                    _ => None,
                };
                if taken.is_none() {
                    let value = value.repr();
                    output::say(&format!(
                        "{}: this cluster's default {name}={value} is not one it takes",
                        self.name
                    ));
                }
                taken
            });
            found.push((name, own.unwrap_or_else(|| fallback.clone())));
        }
        found
    }

    pub fn help(&self, site: &Site, which: Help) -> String {
        let shown: Vec<&Opt> = self
            .options
            .iter()
            .filter(|option| which == Help::Full || option.brief)
            .collect();
        let wide = shown
            .iter()
            .map(|option| option.label().chars().count())
            .max()
            .unwrap_or(0)
            + 2;
        let defaults = self.defaults(site);
        let mut lines = vec![
            format!("{}: {}", self.name, self.summary.here(site)),
            String::new(),
            format!("Usage: {}", self.usage),
        ];
        let mut sections: Vec<&str> = Vec::new();
        for option in &shown {
            if !sections.contains(&option.section) {
                sections.push(option.section);
            }
        }
        for section in sections {
            if which == Help::Full {
                lines.extend([String::new(), format!("{section}:")]);
            }
            for option in shown.iter().filter(|option| option.section == section) {
                let name = option.name();
                let default = defaults
                    .iter()
                    .find(|(own, _)| option.fallback.is_some() && *own == name);
                let own = default.map_or(String::new(), |(_, value)| {
                    format!(" ({} here)", value.said())
                });
                lines.push(format!(
                    "  {:<wide$}{}{own}",
                    option.label(),
                    option.help.here(site)
                ));
            }
        }
        if which == Help::Full {
            for note in &self.notes {
                lines.extend([String::new(), rstrip(&note.here(site)).to_owned()]);
            }
        }
        lines.extend([String::new(), note(self.judges).to_owned()]);
        if which == Help::Brief {
            lines.extend([String::new(), format!("More: {} --help", self.name)]);
        }
        lines.join("\n") + "\n"
    }

    /// The flags of the completion, and for each that takes a value, what completes it.
    fn completion_parts(&self) -> (Vec<String>, Vec<String>) {
        let flagged: Vec<&Opt> = self
            .options
            .iter()
            .filter(|option| !option.is_positional())
            .collect();
        let mut words: Vec<String> = vec!["-h".to_owned(), "--help".to_owned()];
        let mut cases = Vec::new();
        for option in flagged {
            words.extend(option.flags.iter().map(|flag| (*flag).to_owned()));
            if let Takes::Switch { .. } = option.takes {
                words.extend(
                    option
                        .flags
                        .iter()
                        .filter_map(|flag| flag.strip_prefix("--"))
                        .map(|name| format!("--no-{name}")),
                );
            }
            let Takes::Value(taken) = &option.takes else {
                continue;
            };
            // A named completer, else the option's own choices: a fixed set needs no command.
            let named = option
                .complete
                .and_then(|name| COMPLETERS.iter().find(|(own, _)| *own == name));
            let source = match named {
                Some((_, command)) => Some((*command).to_owned()),
                None if !taken.choices.is_empty() => {
                    Some(format!("printf '%s\\n' {}", taken.choices.join(" ")))
                }
                None => None,
            };
            let body = source.map_or("COMPREPLY=()".to_owned(), |source| {
                format!("COMPREPLY=($(compgen -W \"$({source})\" -- \"$cur\"))")
            });
            cases.push(format!(
                "        {}) {body}; return ;;",
                option.flags.join("|")
            ));
        }
        words.sort();
        words.dedup();
        (words, cases)
    }

    /// A bash completion function for this command.
    pub fn completion(&self) -> String {
        let (words, cases) = self.completion_parts();
        let function = format!("_{}", self.name.replace('-', "_"));
        let mut lines = vec![
            format!(
                "# bash completion for {0}, generated by `{0} --completion bash`",
                self.name
            ),
            format!("{function}() {{"),
            "    local cur=${COMP_WORDS[COMP_CWORD]} prev=${COMP_WORDS[COMP_CWORD-1]}".to_owned(),
            "    case \"$prev\" in".to_owned(),
        ];
        lines.extend(cases);
        lines.extend([
            "    esac".to_owned(),
            format!(
                "    COMPREPLY=($(compgen -W \"{}\" -- \"$cur\"))",
                words.join(" ")
            ),
            "}".to_owned(),
            format!("complete -F {function} {}", self.name),
            String::new(),
        ]);
        lines.join("\n")
    }

    /// The options and the theme a command line asks for, after the help, completion and list
    /// of themes, which end the program.
    pub fn parse(&self, site: &Site, words: Vec<String>) -> Result<(Args, Theme), Failure> {
        let set = |name: &str| env::var(name).ok().filter(|value| !value.is_empty());
        let mut words = words;
        let for_scripts = self
            .machine
            .is_some_and(|flag| words.iter().any(|word| word == flag));
        if let Some((name, typed)) = self
            .env
            .and_then(|name| set(name).map(|typed| (name, typed)))
            .filter(|_| !for_scripts)
        {
            let first =
                shell_words(&typed).map_err(|error| self.refused(&format!("${name}: {error}")))?;
            words.splice(0..0, first);
        }
        if let Some((flag, why)) = self.foreign(&words) {
            return Err(self.refused(&format!("{flag}: {why}")));
        }
        self.say_renames(&words);
        let mut args =
            parse(&self.accepted(), &words).map_err(|Refused(why)| self.refused(&why))?;
        let ended = |text: String| output::write(&text).and(Err(Failure::Exit(OK)));
        if args.on("_brief") || args.on("_full") {
            return ended(self.help(
                site,
                if args.on("_full") {
                    Help::Full
                } else {
                    Help::Brief
                },
            ));
        }
        if args.is_set("_completion") {
            return ended(self.completion());
        }
        let needed = self
            .options
            .iter()
            .filter(|option| matches!(option.takes, Takes::Positional { required: true }));
        let missing: Vec<&str> = needed
            .filter(|option| args.text(&option.name()).is_none_or(str::is_empty))
            .map(|option| option.metavar)
            .collect();
        if !missing.is_empty() {
            return Err(self.refused(&format!(
                "{} is required (usage: {})",
                missing.join(" "),
                self.usage
            )));
        }
        let machine = self
            .machine
            .is_some_and(|flag| args.on(&flag.trim_start_matches('-').replace('-', "_")));
        let named = args
            .text("theme")
            .filter(|name| !name.is_empty())
            .map(str::to_owned);
        let named = named
            .or_else(|| set("CLUSTER_THEME"))
            .or_else(|| self.theme_env.and_then(set));
        let flavour = named.as_deref().and_then(Flavour::named);
        if let Some(name) = named.filter(|_| flavour.is_none()) {
            let (name, own) = (repr(&name), Flavour::default().name());
            output::say(&format!(
                "{}: unknown theme {name}, using {own} (try --themes)",
                self.name
            ));
        }
        if let Some(presets) = self.presets {
            presets(&mut args);
        }
        for (name, value) in self.defaults(site) {
            args.or_set(&name, value);
        }
        let color = match args.text("color") {
            _ if machine => When::Never,
            Some("never" | "no" | "off") => When::Never,
            Some("always" | "yes" | "force") => When::Always,
            _ => When::Auto,
        };
        let look = Look {
            flavour: flavour.unwrap_or_default(),
            color,
            ascii: args.on("ascii"),
            wide: args.on("wide"),
        };
        let theme = Theme::detect(look);
        if args.on("themes") {
            ended(swatch(&theme))
        } else {
            Ok((args, theme))
        }
    }
}

/// Every flavour with a strip of its colours, the active one marked.
fn swatch(theme: &Theme) -> String {
    use Role::{Acc, Crit, Hot, Info, Muted, Ok, Own, Part, Text, Warn};
    let mut out = Vec::new();
    for flavour in Flavour::all() {
        let own = Theme::new(flavour, theme.depth, theme.ascii, theme.cols);
        let strip: String = [Ok, Warn, Hot, Crit, Info, Part, Own, Acc, Text, Muted]
            .map(|role| own.paint(role, own.glyphs.full))
            .concat();
        let mark = if flavour == theme.flavour {
            format!("  {}", own.paint(Role::Sub, "(active)"))
        } else {
            String::new()
        };
        out.push(format!(
            "  {}{strip}{mark}",
            own.paint(Style::Bold(Acc), &format!("{:<11}", flavour.name()))
        ));
    }
    out.push(String::new());
    let set = theme.paint(Role::Sub, "Set it for every cluster command with:");
    out.push(format!(
        "  {set} export CLUSTER_THEME={}",
        theme.flavour.name()
    ));
    out.join("\n") + "\n"
}

/// A program of the binary: the name it is called by and what runs it.
#[derive(Debug, Clone, Copy)]
pub struct Program {
    /// The Python module it stands for.
    pub name: &'static str,
    pub main: fn(Vec<String>) -> ExitCode,
}

/// A command of a group: its definition, for the completion of them all, and what runs it.
#[derive(Debug, Clone, Copy)]
pub struct Subcommand {
    /// The word that calls it, "" for the group's own command.
    pub word: &'static str,
    pub command: fn() -> Command,
    pub main: fn(Vec<String>) -> ExitCode,
}

/// A command of subcommands, `NAME [SUB] [OPTIONS]`: without one, the group's own runs.
#[derive(Debug, Clone, Copy)]
pub struct Group {
    pub name: &'static str,
    pub own: Subcommand,
    pub subs: &'static [Subcommand],
}

impl Group {
    pub fn main(&self, words: Vec<String>) -> ExitCode {
        if let Some(sub) = words
            .first()
            .and_then(|word| self.subs.iter().find(|sub| sub.word == word))
        {
            return (sub.main)(words.into_iter().skip(1).collect());
        }
        if matches!(words.as_slice(), [flag, shell, ..] if flag == "--completion" && shell == "bash")
        {
            return run_main(self.name, || output::write(&self.completion()).map(|()| OK));
        }
        (self.own.main)(words)
    }

    /// One bash completion function: the subcommands and the own command's flags at the first
    /// word, then the subcommand's own flags and values.
    fn completion(&self) -> String {
        let name = self.name;
        let function = format!("_{}", name.replace('-', "_"));
        let mut lines = vec![
            format!("# bash completion for {name}, generated by `{name} --completion bash`"),
            format!("{function}() {{"),
            "    local cur=${COMP_WORDS[COMP_CWORD]} prev=${COMP_WORDS[COMP_CWORD-1]} words"
                .to_owned(),
            "    case \"${COMP_WORDS[1]}\" in".to_owned(),
        ];
        // The subcommands first: the own command's branch (*) catches every other word.
        for sub in self.subs.iter().chain([&self.own]) {
            let (words, cases) = (sub.command)().completion_parts();
            let label = if sub.word.is_empty() { "*" } else { sub.word };
            lines.extend([
                format!("        {label})"),
                "            case \"$prev\" in".to_owned(),
            ]);
            lines.extend(cases.iter().map(|case| format!("    {case}")));
            lines.extend([
                "            esac".to_owned(),
                format!("            words=\"{}\" ;;", words.join(" ")),
            ]);
        }
        let own = (self.own.command)().completion_parts().0;
        let first: Vec<&str> = self
            .subs
            .iter()
            .map(|sub| sub.word)
            .chain(own.iter().map(String::as_str))
            .collect();
        lines.extend([
            "    esac".to_owned(),
            format!(
                "    [ \"$COMP_CWORD\" -eq 1 ] && words=\"{}\"",
                first.join(" ")
            ),
            "    COMPREPLY=($(compgen -W \"$words\" -- \"$cur\"))".to_owned(),
            "}".to_owned(),
            format!("complete -F {function} {name}"),
            String::new(),
        ]);
        lines.join("\n")
    }
}
