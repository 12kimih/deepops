//! An INI file as Python's `configparser` reads dnf's: a value may go on in the lines indented
//! below it, a comment has a line of its own, and [DEFAULT] speaks for every section.

use std::fs;
use std::path::Path;
use std::sync::LazyLock;

use ct_text::chars::is_space;
use ct_text::text::{lstrip, rstrip, strip};
use indexmap::IndexMap;
use regex::Regex;

use crate::fixed;

static SECTION: LazyLock<Regex> = LazyLock::new(|| fixed(r"^\[([^\]]+)\]"));
const DEFAULT: &str = "DEFAULT";

type Section = IndexMap<String, Vec<String>>;

#[derive(Debug, Clone, Default)]
pub(super) struct Ini {
    sections: IndexMap<String, Section>,
}

impl Ini {
    /// None for a file that is not in the form; a file that is not there is empty.
    pub(super) fn read(path: &Path) -> Option<Self> {
        let text = fs::read(path).unwrap_or_default();
        let text = String::from_utf8_lossy(&text);
        Ini::parse(&text.replace("\r\n", "\n").replace('\r', "\n"))
    }

    fn parse(text: &str) -> Option<Self> {
        let mut ini = Ini::default();
        let mut section: Option<String> = None;
        let mut option: Option<String> = None;
        let mut indent = 0;
        for line in text.split_inclusive('\n') {
            let value = strip(line);
            let comment = value.starts_with(['#', ';']);
            let mut open = section
                .as_ref()
                .and_then(|name| ini.sections.get_mut(name))
                .zip(option.as_ref())
                .and_then(|(section, option)| section.get_mut(option));
            if value.is_empty() || comment {
                // An empty line may be one of a value's own.
                if let Some(own) = open.filter(|_| !comment) {
                    own.push(String::new());
                }
                continue;
            }
            let depth = line.chars().take_while(|c| is_space(*c)).count();
            if let Some(own) = open.as_mut().filter(|_| depth > indent) {
                own.push(value.to_owned());
                continue;
            }
            indent = depth;
            if let Some(name) = SECTION.captures(value).and_then(|found| found.get(1)) {
                ini.sections.entry(name.as_str().to_owned()).or_default();
                section = Some(name.as_str().to_owned());
                option = None;
                continue;
            }
            let own = section
                .as_ref()
                .and_then(|name| ini.sections.get_mut(name))?;
            let (name, first) = value.split_once(['=', ':'])?;
            let name = rstrip(name).to_lowercase();
            if name.is_empty() {
                return None;
            }
            own.insert(name.clone(), vec![lstrip(first).to_owned()]);
            option = Some(name);
        }
        Some(ini)
    }

    /// The sections but the default one, in their order.
    pub(super) fn sections(&self) -> impl Iterator<Item = &str> {
        self.sections
            .keys()
            .map(String::as_str)
            .filter(|name| *name != DEFAULT)
    }

    pub(super) fn get(&self, section: &str, option: &str) -> Option<String> {
        let own = self.sections.get(section)?;
        let value = own
            .get(option)
            .or_else(|| self.sections.get(DEFAULT)?.get(option))?;
        Some(rstrip(&value.join("\n")).to_owned())
    }
}
