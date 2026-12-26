//! A person's storage as tables, and as the figures of --json.

use ct_sys::time::{day, local, minute};
use ct_term::grid::{Column, Grid, Group};
use ct_term::measure::{size, width};
use ct_term::palette::Role;
use ct_term::theme::{Piece, Theme, piece};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{general, grouped, round};

use super::{Exception, Folder, Part, Sized, Space, Storage};
use crate::disk_report::{Entry, starts_at};

/// A figure that is a plain 0 where there is none.
fn or_none(figure: f64) -> Json {
    if figure == 0.0 {
        0.into()
    } else {
        figure.into()
    }
}

fn list<T>(items: &[T], each: impl Fn(&T) -> Json) -> Json {
    Json::List(items.iter().map(each).collect())
}

impl Space {
    fn to_json(&self) -> Json {
        let mut fields = Map::new();
        for (key, value) in [
            ("where", self.place.as_str().into()),
            ("used", self.used.into()),
            ("warn", self.warn.into()),
            ("hard", self.hard.into()),
            ("files", self.files.into()),
            ("file_warn", self.file_warn.into()),
            ("file_hard", self.file_hard.into()),
        ] {
            fields.insert(key, value);
        }
        if let Some(increase) = &self.increase {
            let mut told = Map::new();
            told.insert("bytes", increase.bytes.into());
            if let Some(until) = increase.until {
                told.insert("until", until.into());
            }
            fields.insert("increase", Json::Map(told));
        }
        if let Some(from) = self.from {
            fields.insert("from", from.into());
        }
        if let Some(exception) = &self.exception {
            let told = object([
                ("factor", exception.factor.into()),
                ("from", exception.from.into()),
                ("until", exception.until.into()),
            ]);
            fields.insert("exception", told);
        }
        Json::Map(fields)
    }

    /// What the exception does now: its end while it holds, its start before, that it ended.
    fn exception_text(&self, now: f64) -> Option<String> {
        let Exception {
            factor,
            from,
            until,
        } = self.exception.as_ref()?;
        let (place, factor) = (&self.place, general(*factor, 6));
        let (first, last) = (day(local(*from)), day(local(*until)));
        Some(if now >= ct_text::number::float(*until) {
            format!("{place}: the exception (limit x{factor}) ended on {last}")
        } else if now < ct_text::number::float(*from) {
            format!("{place}: limit x{factor} from {first} until {last}")
        } else {
            format!("{place}: limit x{factor} (an exception) until {last}, then back")
        })
    }

    fn increase_text(&self) -> Option<String> {
        let increase = self.increase.as_ref()?;
        let until = increase.until.filter(|until| *until != 0);
        let until = until.map_or_else(String::new, |until| {
            format!(" until {}, then back", minute(local(until)))
        });
        let more = size(ct_text::number::float(increase.bytes));
        Some(format!(
            "{}: limit +{more} (a temporary increase){until}",
            self.place
        ))
    }
}

/// How pressing a use is: at the limit, past the warning level, else neither.
fn level(used: f64, warn: Option<f64>, hard: Option<f64>) -> Role {
    let set = |level: Option<f64>| level.filter(|level| *level != 0.0);
    if set(hard).is_some_and(|hard| used >= hard) {
        Role::Crit
    } else if set(warn).is_some_and(|warn| used > warn) {
        Role::Warn
    } else {
        Role::Text
    }
}

fn or_dash(figure: Option<f64>, text: impl Fn(f64) -> String) -> String {
    let figure = figure.filter(|figure| *figure != 0.0);
    figure.map_or_else(|| "-".to_owned(), text)
}

fn counted(figure: Option<f64>) -> String {
    or_dash(figure, |figure| grouped(round(figure)))
}

fn cell(text: impl Into<String>, role: Role) -> Vec<Piece> {
    vec![piece(text, role)]
}

impl Storage {
    pub(super) fn figures(&self) -> Map {
        let folder = |folder: &Folder| {
            object([
                ("where", folder.place.as_str().into()),
                ("path", folder.path.as_str().into()),
                ("bytes", or_none(folder.bytes)),
                ("unused_days", folder.unused_days.into()),
            ])
        };
        let sized = |sized: &Sized| {
            let mut fields = Map::new();
            fields.insert("where", sized.place.as_str().into());
            fields.insert("path", sized.path.as_str().into());
            if sized.path.is_empty() {
                fields.insert("folders", sized.folders.into());
            }
            fields.insert("bytes", or_none(sized.bytes));
            fields.insert("files", sized.files.into());
            Json::Map(fields)
        };
        let scan = |(place, at): &(String, i64)| {
            object([("where", place.as_str().into()), ("time", (*at).into())])
        };
        let part = |part: &Part| {
            object([
                ("where", part.place.as_str().into()),
                ("project", part.project.as_str().into()),
                ("part", part.name.as_str().into()),
                ("bytes", part.bytes.into()),
            ])
        };
        let mut figures = Map::new();
        figures.insert("space", list(&self.space, Space::to_json));
        figures.insert("folders", list(&self.folders, folder));
        figures.insert("sizes", list(&self.sizes, sized));
        figures.insert("scans", list(&self.scans, scan));
        figures.insert("shared", list(&self.shared, part));
        figures
    }

    /// When the filesystems of these rows were scanned.
    fn scanned<'r>(&self, places: &(impl Iterator<Item = &'r str> + Clone)) -> Option<Piece> {
        let shown = |place: &str| places.clone().any(|own| own == place);
        let scans = self.scans.iter().filter(|(place, _)| shown(place));
        let scans: Vec<String> = scans
            .map(|(place, at)| format!("{place} {}", minute(local(*at))))
            .collect();
        (!scans.is_empty()).then(|| piece(format!("scanned {}", scans.join(", ")), Role::Muted))
    }

    fn space(&self, theme: &Theme, user: &str, now: f64) -> String {
        let title = format!("Disk usage of {user}");
        if self.space.is_empty() {
            let none = format!("no space of {user} is counted on any filesystem");
            let mark = width(theme.glyphs.section);
            let cols = 2 + mark + width(&title) + 3 + width(&none);
            return theme.section(&title, cols.min(theme.cols), &[piece(none, Role::Muted)]);
        }
        let mut columns = vec![Column::left("WHERE").wrapping()];
        columns.extend(["USED", "WARN", "LIMIT", "FILES", "WARN", "LIMIT"].map(Column::right));
        let group = |label: &str, first, last| Group {
            label: label.to_owned(),
            first,
            last,
        };
        let mut grid =
            Grid::new(theme, columns).grouped(vec![group("SPACE", 1, 3), group("FILES", 4, 6)]);
        let mut tally = vec![piece("warn: a notice   limit: writes refused", Role::Sub)];
        for row in &self.space {
            let start = row.from.map_or_else(String::new, |from| {
                let entry = Entry {
                    from: ct_text::number::float(from),
                    ..Entry::default()
                };
                format!(" from {}", starts_at(&entry))
            });
            let files_start = if row.file_hard.unwrap_or(0.0) == 0.0 {
                ""
            } else {
                &start
            };
            grid.row(vec![
                cell(&row.place, Role::Text),
                cell(size(row.used), level(row.used, row.warn, row.hard)),
                cell(or_dash(row.warn, size), Role::Muted),
                cell(or_dash(row.hard, size) + &start, Role::Muted),
                cell(
                    counted(row.files),
                    level(row.files.unwrap_or(0.0), row.file_warn, row.file_hard),
                ),
                cell(counted(row.file_warn), Role::Muted),
                cell(counted(row.file_hard) + files_start, Role::Muted),
            ]);
            let notes = [row.exception_text(now), row.increase_text()];
            tally.extend(
                notes
                    .into_iter()
                    .flatten()
                    .map(|note| piece(note, Role::Warn)),
            );
        }
        grid.render(&title, &tally)
    }

    pub(super) fn render(&self, theme: &Theme, user: &str, now: f64) -> String {
        let mut tables = vec![self.space(theme, user, now)];
        if !self.folders.is_empty() {
            let columns = vec![
                Column::left("FOLDER").wrapping(),
                Column::right("SIZE"),
                Column::right("UNUSED"),
                Column::left("WHERE").wrapping(),
            ];
            let mut grid = Grid::new(theme, columns);
            for folder in &self.folders {
                grid.row(vec![
                    cell(&folder.path, Role::Text),
                    cell(size(folder.bytes), Role::Text),
                    cell(format!("{}d", folder.unused_days), Role::Text),
                    cell(&folder.place, Role::Muted),
                ]);
            }
            let mut tally = vec![piece("unused the longest and largest first", Role::Sub)];
            tally.extend(self.scanned(&self.folders.iter().map(|folder| folder.place.as_str())));
            tables.push(grid.render("Folders worth cleaning", &tally));
        }
        if !self.sizes.is_empty() {
            let columns = vec![
                Column::left("FOLDER").wrapping(),
                Column::right("SIZE"),
                Column::right("FILES"),
                Column::left("WHERE").wrapping(),
            ];
            let mut grid = Grid::new(theme, columns);
            for sized in &self.sizes {
                let name = if sized.path.is_empty() {
                    cell(
                        format!("{} smaller folders", grouped(sized.folders)),
                        Role::Muted,
                    )
                } else {
                    cell(&sized.path, Role::Text)
                };
                grid.row(vec![
                    name,
                    cell(size(sized.bytes), Role::Text),
                    cell(
                        counted(Some(ct_text::number::float(sized.files))),
                        Role::Text,
                    ),
                    cell(&sized.place, Role::Muted),
                ]);
            }
            let first = "the largest first, as of the scan: no du needed";
            let mut tally = vec![piece(first, Role::Sub)];
            tally.extend(self.scanned(&self.sizes.iter().map(|sized| sized.place.as_str())));
            tables.push(grid.render("Your folders by size", &tally));
        }
        if !self.shared.is_empty() {
            let columns = vec![
                Column::left("FOLDER").wrapping(),
                Column::right("SIZE"),
                Column::left("PROJECT").wrapping(),
                Column::left("WHERE").wrapping(),
            ];
            let mut grid = Grid::new(theme, columns);
            for part in &self.shared {
                grid.row(vec![
                    cell(&part.name, Role::Text),
                    cell(size(part.bytes), Role::Text),
                    cell(&part.project, Role::Text),
                    cell(&part.place, Role::Muted),
                ]);
            }
            let tally = [piece("what you asked for, the largest first", Role::Sub)];
            tables.push(grid.render("Shared data of yours", &tally));
        }
        tables.join("\n") + "\n"
    }
}
