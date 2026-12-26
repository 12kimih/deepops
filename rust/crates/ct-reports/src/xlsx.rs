//! A workbook of plain tables: Office Open XML (ECMA-376) `SpreadsheetML` at its smallest, which
//! Excel, `LibreOffice` and Google Sheets open: a workbook, one worksheet each, inline strings
//! and one bold style. The first row of a sheet is its header, in bold, and stays in view.

use std::fmt::Write as _;
use std::fs;
use std::path::Path;

use ct_sys::exits::Failure;
use ct_text::number::{float_repr, round_to};

use crate::zip::Zip;

const MAIN: &str = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
const REL: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
const PACKAGE_REL: &str = "http://schemas.openxmlformats.org/package/2006/relationships";
const TYPES: &str = "http://schemas.openxmlformats.org/package/2006/content-types";
const SHEET_TYPE: &str =
    "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml";
const DECLARATION: &str = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\n";
/// What a sheet's name may not hold (Excel refuses it), and its longest.
const NOT_IN_NAME: &str = "[]:*?/\\";
const LONGEST_NAME: usize = 31;

/// One cell.
#[derive(Debug, Clone, PartialEq)]
pub enum Cell {
    Empty,
    Text(String),
    Whole(i64),
    Number(f64),
}

impl Cell {
    /// A figure rounded to so many places, as the tables have them.
    pub fn rounded(value: f64, places: usize) -> Self {
        Cell::Number(round_to(value, places))
    }
}

impl From<&str> for Cell {
    fn from(text: &str) -> Self {
        Cell::Text(text.to_owned())
    }
}

impl From<String> for Cell {
    fn from(text: String) -> Self {
        Cell::Text(text)
    }
}

/// One sheet: its title, its rows, and its columns' widths in characters (none for the
/// application's own).
#[derive(Debug, Clone, Default)]
pub struct Sheet {
    pub title: String,
    pub rows: Vec<Vec<Cell>>,
    pub widths: Vec<String>,
}

/// The letters of a column counted from 0: 0 A, 25 Z, 26 AA.
pub fn column(index: usize) -> String {
    let (mut letters, mut left) = (Vec::new(), index + 1);
    while left > 0 {
        let rest = (left - 1) % 26;
        left = (left - 1).div_euclid(26);
        letters.push(u8::try_from(rest).map_or('A', |rest| char::from(b'A' + rest)));
    }
    letters.iter().rev().collect()
}

/// A text as XML has it, without the control characters XML 1.0 cannot hold.
fn text(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for c in value.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '\t' | '\n' | '\r' => out.push(c),
            c if c < ' ' => {}
            c => out.push(c),
        }
    }
    out
}

/// A text as an attribute in double quotes has it.
fn attribute(value: &str) -> String {
    text(value).replace('"', "&quot;")
}

fn cell(place: &str, value: &Cell, header: bool) -> String {
    let style = if header { " s=\"1\"" } else { "" };
    let number = |digits: String| format!("<c r=\"{place}\"{style}><v>{digits}</v></c>");
    match value {
        Cell::Empty => String::new(),
        Cell::Whole(value) => number(value.to_string()),
        Cell::Number(value) => number(float_repr(*value)),
        Cell::Text(value) => format!(
            "<c r=\"{place}\" t=\"inlineStr\"{style}><is><t xml:space=\"preserve\">{}</t></is></c>",
            text(value)
        ),
    }
}

fn sheet_xml(sheet: &Sheet) -> String {
    let mut out = format!("{DECLARATION}<worksheet xmlns=\"{MAIN}\">");
    if !sheet.rows.is_empty() {
        out.push_str(
            "<sheetViews><sheetView workbookViewId=\"0\"><pane ySplit=\"1\" topLeftCell=\"A2\" \
             activePane=\"bottomLeft\" state=\"frozen\"/></sheetView></sheetViews>",
        );
    }
    if !sheet.widths.is_empty() {
        out.push_str("<cols>");
        for (i, width) in sheet.widths.iter().enumerate() {
            let number = i + 1;
            let _ = write!(
                out,
                "<col min=\"{number}\" max=\"{number}\" width=\"{width}\" customWidth=\"1\"/>"
            );
        }
        out.push_str("</cols>");
    }
    out.push_str("<sheetData>");
    for (r, row) in sheet.rows.iter().enumerate() {
        let number = r + 1;
        let _ = write!(out, "<row r=\"{number}\">");
        for (c, value) in row.iter().enumerate() {
            out.push_str(&cell(&format!("{}{number}", column(c)), value, r == 0));
        }
        out.push_str("</row>");
    }
    out.push_str("</sheetData></worksheet>");
    out
}

/// A title as a sheet's name that Excel takes, with no apostrophe at either end and unlike those
/// taken.
fn sheet_name(title: &str, taken: &[String]) -> String {
    let allowed = |c: char| if NOT_IN_NAME.contains(c) { '_' } else { c };
    let base: String = title.chars().map(allowed).take(LONGEST_NAME).collect();
    let base = match base.trim_matches('\'') {
        "" => "Sheet",
        name => name,
    };
    let is_taken = |name: &str| {
        let name = name.to_lowercase();
        taken.iter().any(|other| other.to_lowercase() == name)
    };
    let (mut name, mut number) = (base.to_owned(), 2);
    while is_taken(&name) {
        let suffix = format!(" ({number})");
        let room = LONGEST_NAME.saturating_sub(suffix.chars().count());
        name = base.chars().take(room).collect::<String>() + &suffix;
        number += 1;
    }
    name
}

const STYLES: &str = "<fonts count=\"2\"><font><sz val=\"11\"/><name val=\"Calibri\"/></font>\
    <font><b/><sz val=\"11\"/><name val=\"Calibri\"/></font></fonts>\
    <fills count=\"2\"><fill><patternFill patternType=\"none\"/></fill>\
    <fill><patternFill patternType=\"gray125\"/></fill></fills>\
    <borders count=\"1\"><border><left/><right/><top/><bottom/><diagonal/></border></borders>\
    <cellStyleXfs count=\"1\"><xf numFmtId=\"0\" fontId=\"0\" fillId=\"0\" borderId=\"0\"/>\
    </cellStyleXfs><cellXfs count=\"2\">\
    <xf numFmtId=\"0\" fontId=\"0\" fillId=\"0\" borderId=\"0\" xfId=\"0\"/>\
    <xf numFmtId=\"0\" fontId=\"1\" fillId=\"0\" borderId=\"0\" xfId=\"0\" applyFont=\"1\"/>\
    </cellXfs></styleSheet>";

/// The workbook's bytes.
pub fn bytes(sheets: &[Sheet]) -> Vec<u8> {
    let mut names: Vec<String> = Vec::new();
    for sheet in sheets {
        names.push(sheet_name(&sheet.title, &names));
    }
    let numbered = |one: &dyn Fn(usize) -> String| (1..=sheets.len()).map(one).collect::<String>();
    let mut zip = Zip::new();
    let types = numbered(&|i| {
        format!("<Override PartName=\"/xl/worksheets/sheet{i}.xml\" ContentType=\"{SHEET_TYPE}\"/>")
    });
    zip.add(
        "[Content_Types].xml",
        &format!(
            "{DECLARATION}<Types xmlns=\"{TYPES}\">\
             <Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/>\
             <Default Extension=\"xml\" ContentType=\"application/xml\"/>\
             <Override PartName=\"/xl/workbook.xml\" \
             ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/>\
             <Override PartName=\"/xl/styles.xml\" \
             ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml\"/>\
             {types}</Types>"
        ),
    );
    zip.add(
        "_rels/.rels",
        &format!(
            "{DECLARATION}<Relationships xmlns=\"{PACKAGE_REL}\">\
             <Relationship Id=\"rId1\" Type=\"{REL}/officeDocument\" Target=\"xl/workbook.xml\"/>\
             </Relationships>"
        ),
    );
    let mut listed = String::new();
    for (i, name) in names.iter().enumerate() {
        let (name, i) = (attribute(name), i + 1);
        let _ = write!(
            listed,
            "<sheet name=\"{name}\" sheetId=\"{i}\" r:id=\"rId{i}\"/>"
        );
    }
    zip.add(
        "xl/workbook.xml",
        &format!(
            "{DECLARATION}<workbook xmlns=\"{MAIN}\" xmlns:r=\"{REL}\"><sheets>{listed}</sheets></workbook>"
        ),
    );
    let related = numbered(&|i| {
        format!(
            "<Relationship Id=\"rId{i}\" Type=\"{REL}/worksheet\" Target=\"worksheets/sheet{i}.xml\"/>"
        )
    });
    zip.add(
        "xl/_rels/workbook.xml.rels",
        &format!(
            "{DECLARATION}<Relationships xmlns=\"{PACKAGE_REL}\">{related}\
             <Relationship Id=\"rId{}\" Type=\"{REL}/styles\" Target=\"styles.xml\"/></Relationships>",
            sheets.len() + 1
        ),
    );
    zip.add(
        "xl/styles.xml",
        &format!("{DECLARATION}<styleSheet xmlns=\"{MAIN}\">{STYLES}"),
    );
    for (i, sheet) in sheets.iter().enumerate() {
        zip.add(
            &format!("xl/worksheets/sheet{}.xml", i + 1),
            &sheet_xml(sheet),
        );
    }
    zip.finish()
}

/// Writes a workbook's bytes where nobody reads yet: whoever keeps it renames it into place.
pub fn put(path: &Path, book: &[u8]) -> Result<(), Failure> {
    #[expect(clippy::disallowed_methods, reason = "a file nobody reads yet")]
    fs::write(path, book).map_err(|error| Failure::file(path, error))
}
