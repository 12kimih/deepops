//! The bill's settings (`bill` in the config of `roles/slurm_usage_report`).

use std::collections::BTreeSet;
use std::path::PathBuf;

use ct_notify::mail::Smtp;
use ct_sys::exits::Failure;
use ct_text::Json;
use ct_text::json::Map;
use indexmap::IndexMap;

/// What one hour of each weighs, or costs.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Rates {
    pub cpu: f64,
    pub gpu: f64,
}

#[derive(Debug, Clone)]
pub struct Bill {
    pub recipients: Vec<String>,
    /// The day of the month a period begins on, 1 to 28.
    pub start_day: i8,
    pub rates: Rates,
    /// "" for a weighted use in place of an amount.
    pub currency: String,
    /// Each person's group; empty where a job's Slurm account is its group.
    pub groups: IndexMap<String, String>,
    pub group_title: String,
    /// The logins in no figure.
    pub exclude: BTreeSet<String>,
    pub admin_groups: BTreeSet<String>,
    pub smtp: Smtp,
    /// Whom the mail is from.
    pub sender: String,
    pub directory: PathBuf,
    /// The energy ledger's config, "" for a bill by hours.
    pub energy: String,
}

/// The keys a bill must have, each with the Python's name of its kind.
const KEYS: [(&str, &str); 11] = [
    ("recipients", "list"),
    ("start_day", "int"),
    ("rates", "dict"),
    ("currency", "str"),
    ("groups", "dict"),
    ("group_title", "str"),
    ("exclude", "list"),
    ("admin_groups", "list"),
    ("smtp", "dict"),
    ("sender", "str"),
    ("dir", "str"),
];

fn is_a(kind: &str, value: &Json) -> bool {
    match kind {
        "list" => matches!(value, Json::List(_)),
        // A flag is a number to Python.
        "int" => matches!(value, Json::Int(_) | Json::Big(_) | Json::Bool(_)),
        "dict" => matches!(value, Json::Map(_)),
        _ => matches!(value, Json::Str(_)),
    }
}

fn rates(given: &Json) -> Option<Rates> {
    let rate = |key: &str| {
        let value = given.get(key);
        let counts = matches!(value, Json::Int(_) | Json::Float(_));
        value.as_float().filter(|value| counts && *value >= 0.0)
    };
    if given.as_map().is_none_or(|given| given.len() != 2) {
        return None;
    }
    Some(Rates {
        cpu: rate("cpu")?,
        gpu: rate("gpu")?,
    })
}

fn texts(list: &Json) -> impl Iterator<Item = String> + '_ {
    list.items().iter().map(|item| item.text().to_owned())
}

impl Bill {
    /// The bill of a config, checked; None for no bill.
    pub fn read(given: &Json, place: &str) -> Result<Option<Self>, Failure> {
        if !given.truthy() {
            return Ok(None);
        }
        let wrong = |what: &str| Failure::CannotRun(format!("{place}: {what}"));
        for (key, kind) in KEYS {
            if !given.find(key).is_some_and(|value| is_a(kind, value)) {
                return Err(wrong(&format!("bill.{key} is missing or not a {kind}")));
            }
        }
        let energy = match given.find("energy") {
            None => "",
            Some(energy) => energy
                .as_str()
                .ok_or_else(|| wrong("bill.energy is not a str"))?,
        };
        let recipients = given.get("recipients").items();
        let is_address = |to: &Json| to.as_str().is_some_and(|to| to.contains('@'));
        if recipients.is_empty() || !recipients.iter().all(is_address) {
            return Err(wrong("bill.recipients are mail addresses, at least one"));
        }
        let start_day = given.get("start_day");
        let start_day = match start_day {
            Json::Bool(flag) => Some(i8::from(*flag)),
            day => day.as_int().and_then(|day| i8::try_from(day).ok()),
        };
        let Some(start_day) = start_day.filter(|day| (1..=28).contains(day)) else {
            return Err(wrong("bill.start_day is a day of the month, 1 to 28"));
        };
        let rates = rates(given.get("rates"))
            .ok_or_else(|| wrong("bill.rates are cpu and gpu, numbers 0 or more"))?;
        let text = |key: &str| given.get(key).text().to_owned();
        if !energy.is_empty() && !text("currency").is_empty() {
            return Err(wrong(
                "bill.currency prices hours by bill.rates; bill.energy uses none",
            ));
        }
        let smtp = Smtp::read(given.get("smtp"), &format!("{place}: bill"))?;
        let sender = smtp.sender(given.get("sender").text()).to_owned();
        if sender.is_empty() {
            return Err(wrong(
                "bill.sender, or bill.smtp.user, says whom the bill is from",
            ));
        }
        let groups = given.get("groups").as_map().into_iter().flat_map(Map::iter);
        Ok(Some(Bill {
            recipients: texts(given.get("recipients")).collect(),
            start_day,
            rates,
            currency: text("currency"),
            groups: groups
                .map(|(login, group)| (login.to_string(), group.text().to_owned()))
                .collect(),
            group_title: text("group_title"),
            exclude: texts(given.get("exclude")).collect(),
            admin_groups: texts(given.get("admin_groups")).collect(),
            smtp,
            sender,
            directory: text("dir").into(),
            energy: energy.to_owned(),
        }))
    }
}
