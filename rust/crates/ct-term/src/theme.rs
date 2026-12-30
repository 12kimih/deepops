//! Colours and glyphs for one output stream.

use std::env;

use ct_sys::output;
use ct_text::number;
use ct_text::text::{lstrip, rstrip};

use crate::measure::width;
use crate::palette::{Flavour, Role};
use crate::tables::INK;
use crate::terminfo;

/// How a text is drawn.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Style {
    #[default]
    Plain,
    In(Role),
    Bold(Role),
    /// A team's name in a line, by its place among the cluster's teams.
    Team(usize),
    /// A team's name in a cell of its own: on its colour.
    Filled(usize),
}

impl From<Role> for Style {
    fn from(role: Role) -> Self {
        Style::In(role)
    }
}

/// A text and how it is drawn: what a cell, a tally or a note is made of.
pub type Piece = (String, Style);

/// A piece of a text in a role.
pub fn piece(text: impl Into<String>, style: impl Into<Style>) -> Piece {
    (text.into(), style.into())
}

/// The characters tables are drawn with, in one of two sets.
#[derive(Debug, Clone, Copy)]
pub struct Glyphs {
    pub section: &'static str,
    pub band: &'static str,
    pub full: &'static str,
    pub empty: &'static str,
    pub rule: &'static str,
    /// The mark of a row that is yours.
    pub own: &'static str,
    pub tee: &'static str,
    pub end: &'static str,
    pub pipe: &'static str,
    pub gap: &'static str,
    pub infinite: &'static str,
    pub arrow: &'static str,
    pub check: &'static str,
    pub cross: &'static str,
}

/// The placeholder of a value there is none of.
pub const NONE: &str = "-";

const ASCII: Glyphs = Glyphs {
    section: "|",
    band: "=",
    full: "#",
    empty: "-",
    rule: "-",
    own: ">",
    tee: "|- ",
    end: "`- ",
    pipe: "|  ",
    gap: "   ",
    infinite: "inf",
    arrow: "->",
    check: "+",
    cross: "x",
};

const UNICODE: Glyphs = Glyphs {
    section: "▎",
    band: "═",
    full: "█",
    empty: "░",
    rule: "─",
    own: "▌",
    tee: "├─ ",
    end: "└─ ",
    pipe: "│  ",
    gap: "   ",
    infinite: "∞",
    arrow: "→",
    check: "✓",
    cross: "✕",
};

/// How many colours a terminal tells apart.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Depth {
    Direct,
    Indexed,
    Sixteen,
}

/// When output is coloured (--color).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum When {
    #[default]
    Auto,
    Always,
    Never,
}

/// What the command line asks of the look of the output.
#[derive(Debug, Clone, Copy, Default)]
pub struct Look {
    pub flavour: Flavour,
    pub color: When,
    pub ascii: bool,
    pub wide: bool,
}

#[derive(Debug, Clone)]
pub struct Theme {
    pub flavour: Flavour,
    /// None without colour.
    pub depth: Option<Depth>,
    pub ascii: bool,
    pub cols: usize,
    pub glyphs: Glyphs,
}

const RESET: &str = "\x1b[0m";
const BOLD: &str = "\x1b[1m";
const REVERSED: &str = "\x1b[7m";
/// The columns of a table nothing has to fit (--wide).
const UNBOUNDED: usize = 1000;

/// Whether the locale's characters are UTF-8, from `$LC_ALL` and what else names it. The C locale
/// counts as UTF-8 unless `$LC_ALL` asks for it: Python runs there in C.UTF-8 (PEP 538).
fn utf8_locale(all: Option<String>, ctype: Option<String>) -> bool {
    match (all, ctype) {
        (Some(all), _) => all.to_lowercase().contains("utf"),
        (None, Some(ctype)) => {
            matches!(ctype.as_str(), "C" | "POSIX") || ctype.to_lowercase().contains("utf")
        }
        (None, None) => true,
    }
}

fn set(name: &str) -> Option<String> {
    env::var(name).ok().filter(|value| !value.is_empty())
}

impl Theme {
    pub fn new(flavour: Flavour, depth: Option<Depth>, ascii: bool, cols: usize) -> Self {
        Theme {
            flavour,
            depth,
            ascii,
            cols,
            glyphs: if ascii { ASCII } else { UNICODE },
        }
    }

    /// The theme of standard output, from the command line and the environment.
    ///
    /// Colour: a terminal, $`NO_COLOR` unset, $TERM not dumb. Depth: 24-bit where $COLORTERM or
    /// terminfo says so, else 256 unless terminfo reports fewer. ASCII without a UTF-8 locale.
    /// Width: $COLUMNS, else the terminal, else 100.
    pub fn detect(look: Look) -> Self {
        let terminal = output::is_terminal();
        let term = env::var("TERM").ok();
        let coloured = match look.color {
            When::Never => false,
            When::Always => true,
            When::Auto => {
                terminal && set("NO_COLOR").is_none() && term.as_deref().unwrap_or("dumb") != "dumb"
            }
        };
        let depth = || match set("COLORTERM").as_deref() {
            Some("truecolor" | "24bit") => Depth::Direct,
            _ => term
                .as_deref()
                .and_then(terminfo::describe)
                .map_or(Depth::Indexed, |found| match found.colours {
                    _ if found.direct => Depth::Direct,
                    Some(1..256) => Depth::Sixteen,
                    _ => Depth::Indexed,
                }),
        };
        let ascii =
            look.ascii || !utf8_locale(set("LC_ALL"), set("LC_CTYPE").or_else(|| set("LANG")));
        let cols = match env::var("COLUMNS")
            .ok()
            .and_then(|text| number::parse_int(&text))
        {
            _ if look.wide => UNBOUNDED,
            Some(cols) if cols > 0 => usize::try_from(cols).unwrap_or(UNBOUNDED),
            _ if terminal => crate::live::window_size().map_or(100, |(cols, _)| cols),
            _ => 100,
        };
        Theme::new(look.flavour, coloured.then(depth), ascii, cols)
    }

    /// The control sequence a style begins with, "" without colour.
    fn prefix(&self, style: Style) -> String {
        let Some(depth) = self.depth else {
            return String::new();
        };
        match style {
            Style::Plain => String::new(),
            // A header is bold wherever it stands.
            Style::In(Role::Head) => format!(
                "{}{BOLD}",
                foreground(self.flavour.colour(Role::Head), depth)
            ),
            Style::In(role) => foreground(self.flavour.colour(role), depth),
            Style::Bold(role) => format!("{}{BOLD}", foreground(self.flavour.colour(role), depth)),
            Style::Team(place) => match self.flavour.team(place) {
                Some(accent) => foreground(accent, depth),
                None => self.prefix(Role::Sub.into()),
            },
            Style::Filled(place) => match self.flavour.team(place) {
                Some(accent) => {
                    let ink = match depth {
                        Depth::Sixteen => "\x1b[30m".to_owned(),
                        _ => foreground(INK, depth),
                    };
                    format!("{ink}{}{BOLD}", ground(accent, depth))
                }
                None => self.prefix(Role::Sub.into()),
            },
        }
    }

    pub fn paint(&self, style: impl Into<Style>, text: &str) -> String {
        let prefix = self.prefix(style.into());
        if prefix.is_empty() || text.is_empty() {
            text.to_owned()
        } else {
            format!("{prefix}{text}{RESET}")
        }
    }

    pub(crate) fn painted(&self, pieces: &[Piece]) -> String {
        pieces
            .iter()
            .map(|(text, style)| self.paint(*style, text))
            .collect()
    }

    /// The role on the ladder of brightness, 0 the brightest; the faintest from 3 on.
    pub fn tone(step: usize) -> Role {
        match step {
            0 => Role::Text,
            1 => Role::Sub,
            2 => Role::Muted,
            _ => Role::Faint,
        }
    }

    /// The role of how full something is; the same thresholds in every command.
    pub fn load(used: f64, total: f64) -> Role {
        if total <= 0.0 {
            return Role::Faint;
        }
        match (100.0 * used / total).floor() {
            95.0.. => Role::Crit,
            80.0.. => Role::Hot,
            50.0.. => Role::Warn,
            _ if used > 0.0 => Role::Ok,
            _ => Role::Faint,
        }
    }

    /// A bar of so many columns, coloured by its load unless a style fixes the fill (a share
    /// rather than a load). No such resource (total 0) is blank: having none here differs from
    /// having none left, which an empty trough would claim.
    pub fn bar(&self, used: i64, total: i64, cols: usize, style: Option<Style>) -> Vec<Piece> {
        if cols == 0 {
            return Vec::new();
        }
        if total <= 0 {
            return vec![(" ".repeat(cols), Style::Plain)];
        }
        let wide = i64::try_from(cols).unwrap_or(i64::MAX);
        let half = total.div_euclid(2);
        let filled = used
            .saturating_mul(wide)
            .saturating_add(half)
            .div_euclid(total)
            .min(wide);
        // Any use at all must be visible.
        let filled = if filled == 0 && used > 0 { 1 } else { filled };
        let filled = usize::try_from(filled).unwrap_or(0);
        let fill =
            style.unwrap_or_else(|| Theme::load(number::float(used), number::float(total)).into());
        vec![
            (self.glyphs.full.repeat(filled), fill),
            piece(self.glyphs.empty.repeat(cols - filled), Role::Rule),
        ]
    }

    /// The bar, painted.
    pub fn painted_bar(&self, used: i64, total: i64, cols: usize, style: Option<Style>) -> String {
        self.painted(&self.bar(used, total, cols, style))
    }

    /// A heading with a tally at its right end, or under it where the two do not fit a line.
    pub fn section(&self, title: &str, cols: usize, tally: &[Piece]) -> String {
        let mark = width(self.glyphs.section);
        let between = "   ";
        let plain: usize = tally.iter().map(|(text, _)| width(text)).sum::<usize>()
            + between.len() * tally.len().saturating_sub(1);
        let head = format!(
            "  {}",
            self.paint(
                Style::Bold(Role::Acc),
                &format!("{}{title}", self.glyphs.section)
            )
        );
        let gap = cols.saturating_sub(2 + mark + width(title) + plain);
        if gap >= 3 || tally.is_empty() {
            let coloured: Vec<_> = tally
                .iter()
                .map(|(text, style)| self.paint(*style, text))
                .collect();
            return format!("{head}{}{}", " ".repeat(gap.max(1)), coloured.join(between));
        }
        let mut pieces = Vec::new();
        for (i, item) in tally.iter().enumerate() {
            if i > 0 {
                pieces.push((between.to_owned(), Style::Plain));
            }
            pieces.push(item.clone());
        }
        format!("{head}\n{}", self.note(&pieces, 2 + mark, 0))
    }

    /// A heading over whole parts (each cluster of `sq -a`): a band of the accent colour, or a
    /// rule of the band's glyph without colour.
    pub fn banner(&self, title: &str, cols: usize) -> String {
        if self.depth.is_some() {
            let text = format!(" {title}");
            let fill = " ".repeat(cols.saturating_sub(2 + width(&text)).max(1));
            return format!(
                "  {}{REVERSED}{text}{fill}{RESET}",
                self.prefix(Style::Bold(Role::Acc))
            );
        }
        let lead = self.glyphs.band.repeat(2);
        let rest = cols
            .saturating_sub(2 + width(&lead) + width(title) + 2)
            .max(2);
        format!("  {lead} {title} {}", self.glyphs.band.repeat(rest))
    }

    pub(crate) fn rule(&self, cols: usize) -> String {
        format!(
            "  {}",
            self.paint(Role::Rule, &self.glyphs.rule.repeat(cols.saturating_sub(2)))
        )
    }

    /// Free text wrapped at spaces to the width, the lines it runs on to indented by `hang`
    /// more columns; no newline at its end.
    pub fn note(&self, pieces: &[Piece], indent: usize, hang: usize) -> String {
        let mut lines: Vec<Vec<Piece>> = vec![Vec::new()];
        let mut used = indent;
        for (text, style) in pieces {
            for word in spaced_words(text) {
                let mut word = word;
                let begun = lines.last().is_some_and(|line| !line.is_empty());
                if begun && used + width(rstrip(word)) > self.cols {
                    lines.push(Vec::new());
                    used = indent + hang;
                    word = lstrip(word);
                }
                if let Some(line) = lines.last_mut().filter(|_| !word.is_empty()) {
                    line.push((word.to_owned(), *style));
                    used += width(word);
                }
            }
        }
        let mut out = Vec::new();
        for (i, mut line) in lines.into_iter().enumerate() {
            if let Some((last, _)) = line.last_mut() {
                last.truncate(rstrip(last).len());
            }
            let indent = if i == 0 { indent } else { indent + hang };
            out.push(format!("{}{}", " ".repeat(indent), self.painted(&line)));
        }
        out.join("\n")
    }
}

/// Each word with the space after it; space before the first is a word of its own.
fn spaced_words(text: &str) -> Vec<&str> {
    let mut found = Vec::new();
    let mut rest = text;
    while !rest.is_empty() {
        let body = lstrip(rest);
        let leading = rest.len() - body.len();
        let end = if leading > 0 {
            leading
        } else {
            let word = rest.find(ct_text::chars::is_space).unwrap_or(rest.len());
            rest.len() - rest.get(word..).map_or(0, |tail| lstrip(tail).len())
        };
        let (word, tail) = rest.split_at(end);
        found.push(word);
        rest = tail;
    }
    found
}

/// The control sequence of a text colour at a depth.
fn foreground(colour: u32, depth: Depth) -> String {
    let [_, r, g, b] = colour.to_be_bytes().map(i64::from);
    match depth {
        Depth::Direct => format!("\x1b[38;2;{r};{g};{b}m"),
        Depth::Indexed => format!("\x1b[38;5;{}m", indexed(r, g, b)),
        Depth::Sixteen => format!("\x1b[{}m", sixteen(r, g, b)),
    }
}

/// The control sequence of the colour behind a text at a depth.
fn ground(colour: u32, depth: Depth) -> String {
    let [_, r, g, b] = colour.to_be_bytes().map(i64::from);
    match depth {
        Depth::Direct => format!("\x1b[48;2;{r};{g};{b}m"),
        Depth::Indexed => format!("\x1b[48;5;{}m", indexed(r, g, b)),
        Depth::Sixteen => format!("\x1b[{}m", sixteen(r, g, b) + 10),
    }
}

/// The nearest of the 256 colours: the better of the 6x6x6 cube and the grey ramp.
fn indexed(r: i64, g: i64, b: i64) -> i64 {
    const LEVELS: [i64; 6] = [0, 95, 135, 175, 215, 255];
    let nearest = |c: i64| {
        (0..)
            .zip(LEVELS)
            .min_by_key(|&(_, level)| (c - level).abs())
            .unwrap_or((0, 0))
    };
    let [red, green, blue] = [r, g, b].map(nearest);
    let away = |cube: [i64; 3]| -> i64 {
        [r, g, b]
            .into_iter()
            .zip(cube)
            .map(|(c, v)| (c - v).pow(2))
            .sum()
    };
    let grey = ((r + g + b).div_euclid(3) - 8 + 5)
        .div_euclid(10)
        .clamp(0, 23);
    let level = 8 + 10 * grey;
    if away([level; 3]) < away([red.1, green.1, blue.1]) {
        232 + grey
    } else {
        16 + 36 * red.0 + 6 * green.0 + blue.0
    }
}

/// The code of the ANSI colour nearest in hue. Distance in RGB would send every pastel to
/// white; mapping by hue keeps green green on a terminal of 16 colours.
fn sixteen(r: i64, g: i64, b: i64) -> i64 {
    let (most, least) = (r.max(g).max(b), r.min(g).min(b));
    let bright = most + least;
    if 100 * (most - least) < 28 * most {
        return if bright >= 340 { 37 } else { 90 };
    }
    let part = |from: i64, to: i64| (60 * (from - to)).div_euclid(most - least);
    let hue = if most == r {
        (part(g, b) + 360).rem_euclid(360)
    } else if most == g {
        part(b, r) + 120
    } else {
        part(r, g) + 240
    };
    let colour = match hue {
        30..90 => 3,
        90..150 => 2,
        150..210 => 6,
        // Mauve, about 267, reads as violet.
        210..255 => 4,
        255..330 => 5,
        _ => 1,
    };
    colour + if bright >= 256 { 90 } else { 30 }
}
