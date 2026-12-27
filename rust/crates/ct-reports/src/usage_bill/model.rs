//! What the page, the workbook and the mail's text all show.

use ct_site::Site;
use ct_site::facts::names;
use ct_text::number::general;
use indexmap::IndexMap;
use jiff::civil::Date;

use super::config::{Bill, Rates};
use super::hours::{Figures, Move, Tally, UNASSIGNED, Used, tally};
use super::period::Period;
use crate::days::listed;
use crate::energy_ledger::config::Split;
use crate::energy_ledger::report::{self, Report};
use crate::figures::with_commas;

/// A lab's energy as the ledger reports it.
#[derive(Debug, Clone, Default)]
pub struct Lab {
    pub name: String,
    pub direct: f64,
    pub common: f64,
    pub total: f64,
    pub percent: f64,
}

/// The energy of a period by lab.
#[derive(Debug, Clone)]
pub struct Power {
    pub labs: Vec<Lab>,
    pub pool: f64,
    pub split: Split,
    /// What runs are charged by their nodes' ratings, and the days with minutes that were.
    pub by_rating: f64,
    pub rated_days: Vec<Date>,
}

impl Power {
    pub fn of(report: &Report) -> Self {
        let lab = |lab: &report::Lab| Lab {
            name: lab.name.clone(),
            direct: lab.direct,
            common: lab.common,
            total: lab.total(),
            percent: lab.percent,
        };
        Power {
            labs: report.labs.iter().map(lab).collect(),
            pool: report.pool.total,
            split: report.split,
            by_rating: report.by_rating,
            rated_days: report.rated_days.clone(),
        }
    }
}

/// What a section's figures are of: the colour it has on the page.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Of {
    Cpu,
    Gpu,
    Combined,
}

impl Of {
    pub(super) fn class(self) -> &'static str {
        match self {
            Of::Cpu => "cpu",
            Of::Gpu => "gpu",
            Of::Combined => "combined",
        }
    }

    fn figure(self, figures: &Figures, rates: Rates) -> f64 {
        match self {
            Of::Cpu => figures.cpu,
            Of::Gpu => figures.gpu,
            Of::Combined => figures.cpu * rates.cpu + figures.gpu * rates.gpu,
        }
    }
}

/// One person or group of a section.
#[derive(Debug, Clone)]
pub(super) struct Row {
    pub(super) name: String,
    /// A person's group, or what a group's energy is made of.
    pub(super) part: String,
    pub(super) value: f64,
    /// Of the section's total, in percent.
    pub(super) share: f64,
    /// The share in the period before; None where there is none to compare with.
    pub(super) before: Option<f64>,
}

#[derive(Debug, Clone)]
pub(super) struct Section {
    pub(super) title: String,
    pub(super) of: Of,
    /// What its names are: people, or the groups' own title.
    pub(super) name: String,
    pub(super) unit: String,
    pub(super) rows: Vec<Row>,
}

/// The bill of a period.
#[derive(Debug, Clone)]
pub struct Model {
    pub title: String,
    /// The cluster's organisation, or "".
    pub org: String,
    pub period: Period,
    pub(super) group_title: String,
    pub(super) total: Figures,
    pub people: usize,
    pub groups: usize,
    /// How the last section's figure comes about.
    pub(super) note: String,
    /// The people by CPU and by GPU, the groups by CPU and by GPU, and the figure that is billed.
    pub(super) by_person: [Section; 2],
    pub(super) by_group: [Section; 2],
    pub(super) billed: Section,
    pub(super) has_before: bool,
    /// The hours of the administrators' maintenance, in no other figure.
    pub(super) maintenance: Figures,
    /// Who changed group within the period.
    pub(super) moved: Vec<Move>,
}

impl Model {
    pub(super) fn sections(&self) -> impl Iterator<Item = &Section> {
        let hours = self.by_person.iter().chain(&self.by_group);
        hours.chain([&self.billed])
    }

    /// Whether a section shows how its shares changed.
    pub(super) fn compares(&self, section: &Section) -> bool {
        section.name != PERSON && self.has_before
    }
}

const PERSON: &str = "사용자";

fn share(value: f64, total: f64) -> f64 {
    if total > 0.0 {
        value / total * 100.0
    } else {
        0.0
    }
}

/// Those with something of a figure, the most first, by name where two have as much.
fn ranked<'a>(all: impl Iterator<Item = (&'a String, f64)>) -> Vec<(&'a String, f64)> {
    let mut found: Vec<_> = all.filter(|(_, value)| *value > 0.0).collect();
    found.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(b.0)));
    found
}

/// The groups of a period, and what they came to together.
struct Groups<'a> {
    of: &'a IndexMap<String, Figures>,
    rates: Rates,
}

impl Groups<'_> {
    fn total(&self, of: Of) -> f64 {
        let mut total = 0.0;
        for figures in self.of.values() {
            total += of.figure(figures, self.rates);
        }
        total
    }

    fn rows(&self, of: Of, before: &Groups<'_>) -> Vec<Row> {
        let (total, earlier) = (self.total(of), before.total(of));
        // None for a group that used nothing at all in the period before.
        let share_before = |group: &str| {
            let figures = before.of.get(group).filter(|_| earlier > 0.0)?;
            Some(share(of.figure(figures, before.rates), earlier))
        };
        let all = self.of.iter();
        let figures = all.map(|(name, figures)| (name, of.figure(figures, self.rates)));
        let row = |(name, value): (&String, f64)| Row {
            name: name.clone(),
            part: String::new(),
            value,
            share: share(value, total),
            before: share_before(name),
        };
        ranked(figures).into_iter().map(row).collect()
    }
}

/// The people by one figure.
fn people_rows(tally: &Tally, of: Of, total: f64) -> Vec<Row> {
    let figure = |figures: &Figures| of.figure(figures, Rates::default());
    let all = tally.people.iter();
    let row = |(name, value): (&String, f64)| Row {
        name: name.clone(),
        part: tally
            .people
            .get(name)
            .map(|person| person.group.clone())
            .unwrap_or_default(),
        value,
        share: share(value, total),
        before: None,
    };
    let people = ranked(all.map(|(name, person)| (name, figure(&person.used))));
    people.into_iter().map(row).collect()
}

/// The section of each group's energy, and its note.
fn energy_section(title: &str, now: &Power, before: Option<&Power>) -> (Section, String) {
    let earlier = |name: &str| {
        let labs = &before?.labs;
        labs.iter()
            .rfind(|lab| lab.name == name)
            .map(|lab| lab.percent)
    };
    let shown = now.labs.iter().filter(|lab| lab.total > 0.0);
    let rows = shown.map(|lab| Row {
        name: if lab.name == report::UNASSIGNED {
            UNASSIGNED.to_owned()
        } else {
            lab.name.clone()
        },
        part: format!(
            "직접 {} + 공동 {}",
            with_commas(lab.direct, 1),
            with_commas(lab.common, 1)
        ),
        value: lab.total,
        share: lab.percent,
        before: earlier(&lab.name),
    });
    let split = match now.split {
        Split::Equal => format!("사용 중인 계정이 있는 {title}에 똑같이 나눈 값."),
        Split::Users => format!("이 기간에 잡을 실행한 {title}에 똑같이 나눈 값."),
        Split::Direct => format!("{title}의 직접 전력에 비례해 나눈 값."),
    };
    let mut note = format!(
        "{title}별 전력량 = 직접 + 공동. 직접: 노드에서 잰 전력을 그 노드의 잡들이 할당받은 CPU와 GPU의 \
         정격 전력 비율로 나눈 값. 공동: 어느 잡도 쓰지 않은 전력(빈 노드, 관리 서버, 유지보수) {} \
         kWh를 {split}",
        with_commas(now.pool, 1)
    );
    if now.by_rating != 0.0 {
        note.push_str(" 전력을 재지 못한 시간만은 잡의 정격 전력 x 시간으로 계산: ");
        note.push_str(&with_commas(now.by_rating, 1));
        note.push_str(" kWh (");
        note.push_str(&listed(&now.rated_days));
        note.push_str(").");
    }
    let section = Section {
        title: format!("{title}별 전력량"),
        of: Of::Combined,
        name: title.to_owned(),
        unit: "전력량(kWh)".to_owned(),
        rows: rows.collect(),
    };
    (section, note)
}

/// The section of what the rates make of the hours, and its note.
fn rated_section(bill: &Bill, rows: Vec<Row>) -> (Section, String) {
    let (title, currency) = (&bill.group_title, &bill.currency);
    let money = !currency.is_empty();
    let rate = |value: f64| general(value, 15);
    let rates = format!(
        "CPU core-hour x {} + GPU-hour x {}",
        rate(bill.rates.cpu),
        rate(bill.rates.gpu)
    );
    let what = if money {
        "청구 금액"
    } else {
        "CPU, GPU 합산 사용 비율"
    };
    let section = Section {
        title: format!("{title}별 {what}"),
        of: Of::Combined,
        name: title.clone(),
        unit: if money {
            format!("금액({currency})")
        } else {
            "가중 사용량".to_owned()
        },
        rows,
    };
    let note = if money {
        format!("{rates} ({currency})")
    } else {
        format!("{rates} 기준 가중 사용량(금액 아님), 비율은 전체 대비 {title}별 비중")
    };
    (section, note)
}

/// The bill of a period: its hours and those of the period before, the hours of maintenance, and,
/// by energy, what the ledger says of the two periods and who changed group.
pub fn model(
    bill: &Bill,
    period: Period,
    (used, before): (&Used, &Used),
    maintenance: Figures,
    power: Option<(&Power, Option<&Power>)>,
    moved: Vec<Move>,
) -> Model {
    let (now, earlier) = (tally(used, bill), tally(before, bill));
    let title = &bill.group_title;
    let rates = bill.rates;
    let groups = Groups {
        of: &now.groups,
        rates,
    };
    let before = Groups {
        of: &earlier.groups,
        rates,
    };
    let section = |title: &str, name: &str, of: Of, rows| Section {
        title: format!("{title}별 {}", if of == Of::Cpu { "CPU" } else { "GPU" }),
        of,
        name: name.to_owned(),
        unit: "사용량(h)".to_owned(),
        rows,
    };
    let hours = [Of::Cpu, Of::Gpu];
    let by_person =
        hours.map(|of| section(PERSON, PERSON, of, people_rows(&now, of, groups.total(of))));
    let by_group = hours.map(|of| section(title, title, of, groups.rows(of, &before)));
    let (billed, note) = match power {
        Some((power, before)) => energy_section(title, power, before),
        None => rated_section(bill, groups.rows(Of::Combined, &before)),
    };
    let site = Site::load();
    let named = names(site.get("name").text(), site.get("title").text());
    let named = named.ok().flatten();
    let org = named
        .as_ref()
        .and_then(|names| names.title.strip_suffix(" cluster"));
    let cluster = named.as_ref().map_or("클러스터", |names| &names.title_ko);
    Model {
        title: format!("{cluster} 자원 사용 리포트"),
        org: org.unwrap_or_default().to_owned(),
        period,
        group_title: title.clone(),
        total: Figures::sum(now.groups.values()),
        people: now.people.len(),
        groups: now.groups.len(),
        note,
        by_person,
        by_group,
        billed,
        has_before: !earlier.groups.is_empty(),
        maintenance,
        moved,
    }
}
