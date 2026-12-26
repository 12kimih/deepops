//! `usage storage`: a person's space on each filesystem against its levels, their folders worth
//! cleaning and by size, their parts of the shared data, and their files on the scratch space due
//! to go. All from Prometheus, but for the scratch list, which is in the person's own directory.

use std::io::ErrorKind;
use std::path::Path;
use std::process::ExitCode;

use ct_cli::{Command, Opt, Said, run_main};
use ct_prom::api::{At, Error, Prometheus};
use ct_site::Site;
use ct_storage::{Error as Fault, scratch_space};
use ct_sys::exits::{CANNOT_RUN, Failure, Judges, UNKNOWN};
use ct_sys::output;
use ct_sys::time::{day, local, minute};
use ct_term::grid::{Column, Grid, Group};
use ct_term::measure::{size, width};
use ct_term::palette::Role;
use ct_term::theme::{Piece, Theme, piece};
use ct_text::Json;
use ct_text::json::{Map, object};
use ct_text::number::{general, grouped, parse_int, round, truncate};
use indexmap::IndexMap;

use crate::disk_report::{self, Entry, Place, exports, series, starts_at, usage_command};
use crate::io_report::quoted;
use crate::rules::{self, Row};
use crate::usage::{Context, JSON_NOTE, Lines, Shown, table};

/// What the scratch cleanup calls each person's list.
const LIST_NAME: &str = ".purge-list";

/// What the cluster does not run, the help leaves out.
fn note() -> Said {
    Said::from(
        "\
Sources, all read from Prometheus (nothing is measured here):
  space    the disk quota metrics: bytes and files on each counted filesystem, the warn
           level (a notice) and the limit (the kernel refuses the write past it; over
           NFS the error comes at a later write, at fsync or at close, so check them; a
           limit announced and not enforced yet, from the moment shown with it).
           The host itself answers `quota -s` with the live figures. An exception
           (a larger limit approved for a while) shows its factor and its end.
  folders  the folders worth cleaning: unused past the stale period, the largest and
           longest unused first, from each filesystem's last scan (its time shown; the
           scans run on their own schedules, not daily everywhere).
  sizes    all your folders by size (one level below your home), the largest first,
           with their files, as of the same scan: read it instead of running du,
           which loads the disk for everyone. Your home's own files (not in a folder)
           are the row of the home itself; past the largest folders the rest are one
           row.",
    )
    .and_where(
        "shared",
        " Your folders in a collaboration folder are listed as well.",
    )
    .and(
        "
",
    )
    .and_where(
        "shared",
        "  shared   the shared data you asked for (its ledger records who), the largest first:
           what a notice about the shared data's budget is about.
",
    )
    .and_where(
        "scratch",
        "  scratch  the scratch cleanup's list of your files unused for its stale period, each
           with the date it goes unless you use it (read or write) before.
",
    )
    .and("The Grafana dashboard \"Storage by person\" shows the same series over time.")
}

pub fn command() -> Command {
    let options = vec![
        Opt::user("NAME", "someone else's figures instead of yours"),
        Opt::valued(
            &["--top"],
            "N",
            Said::from("rows per table of folders")
                .and_where("scratch", " and scratch files")
                .and(" (default 10)"),
        )
        .checked("int", |text| parse_int(text).is_some()),
        Opt::json(
            Said::from("one object, schema 1 (below): space, folders, sizes, scans")
                .and_where("scratch", ", scratch"),
        ),
    ];
    let name = usage_command();
    let summary = Said::from("your space and files against their limits")
        .and_where("folders", ", folders worth cleaning")
        .and_where("scratch", ", scratch files due to go");
    Command {
        usage: format!("{name} [OPTIONS]"),
        machine: Some("--json"),
        notes: vec![note(), JSON_NOTE.into()],
        summary_ko: Said::from("내 사용량과 파일 수, 경고 수준과 한도")
            .and_where("folders", ", 정리 후보 폴더")
            .and_where("scratch", ", 정리 예정 /scratch 파일"),
        judges: Judges::Risk,
        ..Command::new(name, summary, options)
    }
}

/// A temporary larger limit approved for the person.
struct Exception {
    factor: f64,
    from: i64,
    /// The limit is back then.
    until: i64,
}

/// What the person asked to have for a while, and its end once told.
struct Increase {
    bytes: i64,
    until: Option<i64>,
}

/// A person on a filesystem; a figure Prometheus does not have is none.
#[derive(Default)]
struct Space {
    place: String,
    used: f64,
    warn: Option<f64>,
    hard: Option<f64>,
    files: Option<f64>,
    file_warn: Option<f64>,
    file_hard: Option<f64>,
    increase: Option<Increase>,
    /// When an announced limit starts.
    from: Option<i64>,
    exception: Option<Exception>,
}

struct Folder {
    place: String,
    path: String,
    bytes: f64,
    unused_days: i64,
}

struct Sized {
    place: String,
    /// "" for those not listed one by one, so many of them together.
    path: String,
    folders: i64,
    bytes: f64,
    files: i64,
}

/// An entry of the shared data the person asked for.
struct Part {
    place: String,
    project: String,
    name: String,
    bytes: f64,
}

struct Storage {
    space: Vec<Space>,
    folders: Vec<Folder>,
    sizes: Vec<Sized>,
    /// When each filesystem's folders were last weighed.
    scans: Vec<(String, i64)>,
    shared: Vec<Part>,
}

/// The questions about one person.
struct Asked<'a> {
    prometheus: &'a Prometheus,
    /// The labels that pick them.
    pick: String,
    site: &'a Site,
}

/// The figures of a place, or of a folder there.
type Figures<K> = IndexMap<K, f64>;

impl Asked<'_> {
    fn get(&self, by: &str, metric: &str, more: &str) -> String {
        format!("max by ({by}) ({metric}{{{}{more}}})", self.pick)
    }

    fn places(&self, expression: &str) -> Result<Figures<Place>, Error> {
        let found = series(self.prometheus, expression, ["filesystem"], At::Now)?.into_iter();
        Ok(found
            .map(|((host, [filesystem]), value)| (Place { host, filesystem }, value))
            .collect())
    }

    fn at_places(&self, metric: &str) -> Result<Figures<Place>, Error> {
        self.places(&self.get("host, filesystem", metric, ""))
    }

    fn paths(&self, metric: &str) -> Result<Figures<(Place, String)>, Error> {
        let expression = self.get("host, filesystem, path", metric, "");
        let labels = ["filesystem", "path"];
        let found = series(self.prometheus, &expression, labels, At::Now)?.into_iter();
        Ok(found
            .map(|((host, [filesystem, path]), value)| ((Place { host, filesystem }, path), value))
            .collect())
    }

    /// The places of the figures, in the site's order.
    fn in_order<'f>(&self, places: impl Iterator<Item = &'f Place>) -> Vec<Place> {
        let mut places: Vec<Place> = places.cloned().collect();
        places.sort_by_cached_key(|place| place.order(self.site));
        places.dedup();
        places
    }

    fn space(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Space>, Error> {
        let kind = |metric: &str, kind: &str| {
            let more = format!(", kind=\"{kind}\"");
            self.places(&self.get("host, filesystem", metric, &more))
        };
        let used = self.at_places("disk_quota_used_bytes")?;
        let warn = kind("disk_quota_limit_bytes", "warn")?;
        let hard = kind("disk_quota_limit_bytes", "hard")?;
        let files = self.at_places("disk_quota_used_inodes")?;
        let file_warn = kind("disk_quota_limit_inodes", "warn")?;
        let file_hard = kind("disk_quota_limit_inodes", "hard")?;
        let starts = self.at_places("disk_quota_limit_from_timestamp_seconds")?;
        let factor = self.at_places("disk_quota_exception_factor")?;
        let from = self.at_places("disk_quota_exception_from_timestamp_seconds")?;
        let until = self.at_places("disk_quota_exception_until_timestamp_seconds")?;
        let more = self.at_places("disk_quota_increase_bytes")?;
        let more_until = self.at_places("disk_quota_increase_until_timestamp_seconds")?;
        let row = |place: Place| {
            let of = |figures: &Figures<Place>| figures.get(&place).copied();
            let whole = |figures: &Figures<Place>| of(figures).map(truncate);
            let increase = whole(&more).filter(|bytes| *bytes != 0);
            Some(Space {
                used: of(&used)?,
                warn: of(&warn),
                hard: of(&hard),
                files: of(&files),
                file_warn: of(&file_warn),
                file_hard: of(&file_hard),
                increase: increase.map(|bytes| Increase {
                    bytes,
                    until: whole(&more_until),
                }),
                from: of(&starts).filter(|from| *from != 0.0).map(truncate),
                exception: of(&factor).zip(whole(&from)).zip(whole(&until)).map(
                    |((factor, from), until)| Exception {
                        factor,
                        from,
                        until,
                    },
                ),
                place: name(&place),
            })
        };
        Ok(self
            .in_order(used.keys())
            .into_iter()
            .filter_map(row)
            .collect())
    }

    fn folders(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Folder>, Error> {
        let bytes = self.paths("disk_cleanup_candidate_bytes")?;
        let unused = self.paths("disk_cleanup_candidate_unused_days")?;
        let mut folders: Vec<Folder> = both(&bytes, &unused)
            .map(|key| Folder {
                place: name(&key.0),
                path: key.1.clone(),
                bytes: bytes.get(key).copied().unwrap_or(0.0),
                unused_days: unused.get(key).copied().map_or(0, truncate),
            })
            .collect();
        let worth = |folder: &Folder| folder.bytes * ct_text::number::float(folder.unused_days);
        folders.sort_by(|one, other| {
            let by_worth = worth(other).total_cmp(&worth(one));
            by_worth.then_with(|| one.path.cmp(&other.path))
        });
        Ok(folders)
    }

    fn sizes(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Sized>, Error> {
        let bytes = self.paths("disk_folder_bytes")?;
        let files = self.paths("disk_folder_files")?;
        let mut sizes: Vec<Sized> = both(&bytes, &files)
            .map(|key| Sized {
                place: name(&key.0),
                path: key.1.clone(),
                folders: 0,
                bytes: bytes.get(key).copied().unwrap_or(0.0),
                files: files.get(key).copied().map_or(0, truncate),
            })
            .collect();
        sizes.sort_by(|one, other| {
            let by_size = other.bytes.total_cmp(&one.bytes);
            by_size.then_with(|| one.path.cmp(&other.path))
        });
        let bytes = self.at_places("disk_folder_rest_bytes")?;
        let files = self.at_places("disk_folder_rest_files")?;
        let folders = self.at_places("disk_folder_rest_folders")?;
        let places = bytes.keys().chain(files.keys()).chain(folders.keys());
        sizes.extend(self.in_order(places).into_iter().map(|place| {
            let whole = |of: &Figures<Place>| of.get(&place).copied().map_or(0, truncate);
            Sized {
                place: name(&place),
                path: String::new(),
                folders: whole(&folders),
                bytes: bytes.get(&place).copied().unwrap_or(0.0),
                files: whole(&files),
            }
        }));
        Ok(sizes)
    }

    fn shared(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Part>, Error> {
        let by = "host, filesystem, project, part";
        let expression = self.get(by, "disk_quota_project_part_bytes", ", held=\"person\"");
        let labels = ["filesystem", "project", "part"];
        let found = series(self.prometheus, &expression, labels, At::Now)?.into_iter();
        let mut parts: Vec<Part> = found
            .map(|((host, [filesystem, project, part]), bytes)| Part {
                place: name(&Place { host, filesystem }),
                project,
                name: part,
                bytes,
            })
            .collect();
        parts.sort_by(|one, other| {
            let by_size = other.bytes.total_cmp(&one.bytes);
            by_size.then_with(|| (&one.project, &one.name).cmp(&(&other.project, &other.name)))
        });
        Ok(parts)
    }

    fn collect(&self, top: usize) -> Result<Storage, Error> {
        let shared = exports(self.prometheus, At::Now)?;
        let name = |place: &Place| place.name(shared.contains(place));
        let scans =
            self.places("max by (host, filesystem) (disk_cleanup_scan_timestamp_seconds)")?;
        let scan = |place: Place| {
            let at = scans.get(&place).copied().map_or(0, truncate);
            (name(&place), at)
        };
        let mut storage = Storage {
            space: self.space(&name)?,
            folders: self.folders(&name)?,
            sizes: self.sizes(&name)?,
            scans: self.in_order(scans.keys()).into_iter().map(scan).collect(),
            shared: self.shared(&name)?,
        };
        storage.folders.truncate(top);
        storage.shared.truncate(top);
        Ok(storage)
    }
}

/// The keys of two figures, those of the first before what the other has more.
fn both<'f, K: std::hash::Hash + Eq>(
    first: &'f Figures<K>,
    other: &'f Figures<K>,
) -> impl Iterator<Item = &'f K> {
    let more = other.keys().filter(|key| !first.contains_key(*key));
    first.keys().chain(more)
}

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
    fn figures(&self) -> Map {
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

    fn render(&self, theme: &Theme, user: &str, now: f64) -> String {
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

/// The scratch cleanup's view of the person's files; nothing without a scratch space here. The
/// names in it are bytes, whatever they are.
fn scratch(asked: &rules::Asked<'_>, top: usize) -> Result<Vec<u8>, Failure> {
    let root = asked
        .part("scratch")
        .map_or("", |part| part.get("root").text());
    if root.is_empty() || !Path::new(root).is_dir() {
        return Ok(Vec::new());
    }
    let user = asked.user;
    match scratch_space::show(root, user, asked.now, LIST_NAME, Some(top)) {
        Ok(shown) => Ok([b"\n", shown.bytes().as_slice()].concat()),
        // The list is in the person's own directory: the counts above are for everyone.
        Err(Fault::System { error, .. }) if error.kind() == ErrorKind::PermissionDenied => {
            let why = format!(
                "\nThe file by file list is in {user}'s own directory: only they can read it.\n"
            );
            Ok(why.into_bytes())
        }
        Err(error) => Err(error.ends(usage_command())),
    }
}

fn show(words: Vec<String>) -> Result<u8, Failure> {
    let site = Site::load();
    let (args, theme) = command().parse(&site, words)?;
    let name = usage_command();
    let top = args.text("top").map_or(Some(10), parse_int).unwrap_or(0);
    if top < 1 {
        output::say(&format!("{name}: --top takes a whole number from 1"));
        return Ok(CANNOT_RUN);
    }
    let top = usize::try_from(top).unwrap_or(usize::MAX);
    let context = Context::of(site, args.text("user"), None)?;
    let Some(prometheus) = &context.prometheus else {
        output::say(&format!("{name}: no prometheus_url"));
        return Ok(UNKNOWN);
    };
    let asked = context.asked();
    let storage = Asked {
        prometheus,
        pick: format!("user={}", quoted(&context.user)),
        site: &context.site,
    };
    let storage = storage.collect(top)?;
    let rows: Vec<Row> = vec![
        disk_report::measure(&asked)?,
        rules::scratch(&asked).or_else(|why| why.row(asked.language, "scratch-purge"))?,
    ];
    let listed = scratch(&asked, top)?;
    let shown = Shown {
        command: name,
        user: &context.user,
        rows: &rows,
        figures: storage.figures(),
    };
    let json = args.on("json");
    let status = shown.emit(json, || {
        let title = format!("Storage of {}", context.user);
        table(&rows, &theme, &title, Lines::Every)
            + &storage.render(&theme, &context.user, asked.now)
    })?;
    if !json {
        output::write_bytes(&listed)?;
    }
    Ok(status)
}

pub fn main(words: Vec<String>) -> ExitCode {
    run_main(usage_command(), || show(words))
}
