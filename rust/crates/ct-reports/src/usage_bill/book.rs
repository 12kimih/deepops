//! The bill as a workbook: a summary, the groups, the figure that is billed, and the people.

use indexmap::IndexMap;

use super::hours::Figures;
use super::model::{Model, Section};
use super::page::{MOVED, moved};
use crate::xlsx::{Cell, Sheet};

fn count(number: usize) -> Cell {
    Cell::Whole(i64::try_from(number).unwrap_or(i64::MAX))
}

/// A total of hours: a whole 0 where there was nothing to add up.
fn total(of: Figures, value: f64) -> Cell {
    if of.none {
        Cell::Whole(0)
    } else {
        Cell::rounded(value, 2)
    }
}

fn heads(names: &[&str]) -> Vec<Cell> {
    names.iter().map(|name| Cell::from(*name)).collect()
}

fn sheet(title: &str, rows: Vec<Vec<Cell>>, widths: &[u8]) -> Sheet {
    Sheet {
        title: title.to_owned(),
        rows,
        widths: widths.iter().map(u8::to_string).collect(),
    }
}

/// What one has in the sections by CPU and by GPU.
#[derive(Default)]
struct Both<'a> {
    group: &'a str,
    /// Hours and share, by CPU and by GPU.
    figures: [(f64, f64); 2],
}

/// Everyone of the two sections, the most GPU, then CPU, hours first.
fn both(sections: &[Section; 2]) -> Vec<(&str, Both<'_>)> {
    let mut found: IndexMap<&str, Both<'_>> = IndexMap::new();
    for (i, section) in sections.iter().enumerate() {
        for row in &section.rows {
            let one = found.entry(&row.name).or_default();
            if one.group.is_empty() {
                one.group = &row.part;
            }
            if let Some(figures) = one.figures.get_mut(i) {
                *figures = (row.value, row.share);
            }
        }
    }
    let mut found: Vec<_> = found.into_iter().collect();
    found.sort_by(|(a_name, a), (b_name, b)| {
        let [(a_cpu, _), (a_gpu, _)] = a.figures;
        let [(b_cpu, _), (b_gpu, _)] = b.figures;
        b_gpu
            .total_cmp(&a_gpu)
            .then(b_cpu.total_cmp(&a_cpu))
            .then(a_name.cmp(b_name))
    });
    found
}

fn figure_cells(of: &Both<'_>) -> impl Iterator<Item = Cell> {
    let cells = of
        .figures
        .map(|(hours, share)| [Cell::rounded(hours, 2), Cell::rounded(share, 4)]);
    cells.into_iter().flatten()
}

/// The workbook's sheets.
pub fn sheets(model: &Model) -> Vec<Sheet> {
    let title = model.group_title.as_str();
    let (all, repairs) = (model.total, model.maintenance);
    let mut summary = vec![
        heads(&["항목", "값"]),
        vec!["기간".into(), model.period.to_string().into()],
        vec!["CPU 사용량(h)".into(), total(all, all.cpu)],
        vec!["GPU 사용량(h)".into(), total(all, all.gpu)],
        vec!["활성 사용자 수".into(), count(model.people)],
        vec![format!("활성 {title} 수").into(), count(model.groups)],
        vec!["계산 기준".into(), model.note.as_str().into()],
        vec![
            "유지보수 CPU 사용량(h, 합계 제외)".into(),
            total(repairs, repairs.cpu),
        ],
        vec![
            "유지보수 GPU 사용량(h, 합계 제외)".into(),
            total(repairs, repairs.gpu),
        ],
    ];
    if !model.moved.is_empty() {
        summary.push(vec![MOVED.into(), moved(model).into()]);
    }
    let hours = ["CPU(h)", "CPU 비율(%)", "GPU(h)", "GPU 비율(%)"];
    let mut groups = vec![heads(&[&["순위", title], &hours[..]].concat())];
    for (i, (name, of)) in both(&model.by_group).into_iter().enumerate() {
        let named = [count(i + 1), name.into()].into_iter();
        groups.push(named.chain(figure_cells(&of)).collect());
    }
    let billed = &model.billed;
    let mut combined = vec![heads(&["순위", title, &billed.unit, "비율(%)", "내역"])];
    for (i, row) in billed.rows.iter().enumerate() {
        combined.push(vec![
            count(i + 1),
            row.name.as_str().into(),
            Cell::rounded(row.value, 2),
            Cell::rounded(row.share, 4),
            row.part.as_str().into(),
        ]);
    }
    let mut people = vec![heads(&[&["순위", "사용자", title], &hours[..]].concat())];
    for (i, (name, of)) in both(&model.by_person).into_iter().enumerate() {
        let named = [count(i + 1), name.into(), of.group.into()].into_iter();
        people.push(named.chain(figure_cells(&of)).collect());
    }
    vec![
        sheet("요약", summary, &[22, 60]),
        sheet(
            &format!("{title}별 사용량"),
            groups,
            &[8, 22, 14, 14, 14, 14],
        ),
        sheet(&billed.title, combined, &[8, 22, 18, 14, 34]),
        sheet("사용자별 사용량", people, &[8, 18, 22, 14, 14, 14, 14]),
    ]
}
