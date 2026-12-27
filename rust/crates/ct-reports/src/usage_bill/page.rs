//! The bill as a page and as the mail's plain text.

use std::fmt::Write as _;

use super::model::{Model, Of, Section};
use crate::figures::with_commas;
use crate::html::escape;

/// Adds formatted text; a `String` takes every write.
macro_rules! push {
    ($out:expr, $($text:tt)*) => { let _ = write!($out, $($text)*); };
}

const STYLE: &str = "body{font-family:'Segoe UI',Arial,sans-serif;background:#f4f6fb;color:#333;padding:20px}\
    .c{max-width:980px;margin:0 auto;background:#fff;padding:32px;border-radius:12px}\
    h1{color:#003b6f;text-align:center;border-bottom:2px solid #eee;padding-bottom:15px;font-size:1.5em}\
    h2{color:#0056b3;margin-top:36px;border-left:5px solid #28a745;padding-left:10px}\
    h2.gpu{border-color:#ff5722;color:#ff5722}h2.combined{border-color:#00897b;color:#00897b}\
    .s{background:#eef7ff;padding:16px;border-radius:10px;margin:20px 0;border-left:5px solid #0056b3}\
    .s td{border:none;font-size:1.1em}.s b{color:#0056b3}\
    table{width:100%;border-collapse:collapse;margin-bottom:20px}\
    th{background:#0056b3;color:#fff;padding:8px;text-align:left}td{padding:6px 8px;border-bottom:1px solid #eee}\
    .v{text-align:right;font-family:monospace}.p{text-align:right;font-weight:bold}.m{font-size:.82em;color:#888}\
    .bg{background:#e0e0e0;border-radius:4px;height:10px;width:120px}.f{height:10px;border-radius:4px;background:#28a745}\
    .f.gpu{background:#ff5722}.f.combined{background:#00897b}.n{background:#f0f8f7;border-left:4px solid #00897b;\
    padding:10px 14px;color:#355}.up{color:#e53935;font-weight:bold}.dn{color:#1e88e5;font-weight:bold}";

/// A share, with more digits where two would show nothing.
fn percent(share: f64) -> String {
    if share > 0.0 && share < 0.01 {
        format!("{share:.4}%")
    } else {
        format!("{share:.2}%")
    }
}

/// How a share changed since the period before, and the class it has on the page.
fn trend(share: f64, before: Option<f64>) -> (String, &'static str) {
    let Some(before) = before else {
        return ("-".to_owned(), "m");
    };
    let change = share - before;
    if change > 0.01 {
        (format!("▲ {change:+.2}%p"), "up")
    } else if change < -0.01 {
        (format!("▼ {change:+.2}%p"), "dn")
    } else {
        ("─".to_owned(), "m")
    }
}

fn maintenance(model: &Model) -> String {
    let [cpu, gpu] =
        [model.maintenance.cpu, model.maintenance.gpu].map(|hours| with_commas(hours, 2));
    format!("관리자 유지보수 작업 (합계 제외): CPU {cpu} h, GPU {gpu} h")
}

/// Who changed group within the period, one after the other; "" for nobody.
pub(super) fn moved(model: &Model) -> String {
    let each = model.moved.iter().map(|one| {
        let (user, had, now, day) = (&one.user, &one.had, &one.now, one.day);
        format!("{user} ({had} → {now}, {day}부터)")
    });
    each.collect::<Vec<_>>().join(", ")
}

/// How it is introduced.
pub(super) const MOVED: &str = "기간 중 소속이 바뀐 사용자";

fn section(model: &Model, section: &Section, out: &mut String) {
    let (class, compares) = (section.of.class(), model.compares(section));
    push!(out, "<h2 class='{class}'>{}</h2>", escape(&section.title));
    if section.of == Of::Combined {
        push!(out, "<div class='n'>{}</div>", escape(&model.note));
    }
    push!(
        out,
        "<table><tr><th>순위</th><th>{}</th><th class='v'>{}</th><th class='p'>비율</th><th>그래프</th>{}</tr>",
        escape(&section.name),
        escape(&section.unit),
        if compares {
            "<th>이전 기간 대비</th>"
        } else {
            ""
        }
    );
    if section.rows.is_empty() {
        let columns = if compares { 6 } else { 5 };
        push!(
            out,
            "<tr><td colspan='{columns}' style='text-align:center'>데이터 없음</td></tr>"
        );
    }
    for (i, row) in section.rows.iter().enumerate() {
        let part = if row.part.is_empty() {
            String::new()
        } else {
            format!(" <span class='m'>({})</span>", escape(&row.part))
        };
        push!(
            out,
            "<tr><td style='text-align:center'>{}</td><td>{}{part}</td><td class='v'>{}</td>\
             <td class='p'>{}</td><td><div class='bg'><div class='f {class}' \
             style='width:{:.2}%'></div></div></td>",
            i + 1,
            escape(&row.name),
            with_commas(row.value, 2),
            percent(row.share),
            row.share.min(100.0)
        );
        if compares {
            let (change, class) = trend(row.share, row.before);
            push!(out, "<td class='{class}'>{}</td>", escape(&change));
        }
        *out += "</tr>";
    }
    *out += "</table>";
}

/// The bill as a page, signed with the host that made it.
pub fn page(model: &Model, host: &str) -> String {
    let title = escape(&model.title);
    let mut out = format!(
        "<html><head><meta charset='utf-8'><style>{STYLE}</style></head><body><div class='c'>\
         <h1>{title}</h1><p style='text-align:center'>기간: {}</p><table class='s'><tr>\
         <td>CPU: <b>{} h</b></td><td>GPU: <b>{} h</b></td>\
         <td>활성 사용자: <b>{}</b></td><td>활성 {}: <b>{}</b></td></tr></table><p class='m'>{}</p>",
        model.period,
        with_commas(model.total.cpu, 2),
        with_commas(model.total.gpu, 2),
        model.people,
        escape(&model.group_title),
        model.groups,
        escape(&maintenance(model))
    );
    if !model.moved.is_empty() {
        push!(out, "<p class='m'>{MOVED}: {}</p>", escape(&moved(model)));
    }
    for one in model.sections() {
        section(model, one, &mut out);
    }
    let on = if host.is_empty() {
        String::new()
    } else {
        format!(" on {}", escape(host))
    };
    out + &format!(
        "<p style='text-align:center;color:#999;margin-top:40px'>deepops slurm-usage-report{on}</p></div></body></html>"
    )
}

/// The mail's plain text.
pub fn body(model: &Model) -> String {
    let mut lines = vec![
        model.title.clone(),
        format!("기간: {}", model.period),
        String::new(),
        format!(
            "CPU {} h, GPU {} h, 활성 사용자 {}, 활성 {} {}",
            with_commas(model.total.cpu, 2),
            with_commas(model.total.gpu, 2),
            model.people,
            model.group_title,
            model.groups
        ),
        maintenance(model),
    ];
    if !model.moved.is_empty() {
        lines.push(format!("{MOVED}: {}", moved(model)));
    }
    lines.extend([String::new(), model.billed.title.clone()]);
    for (i, row) in model.billed.rows.iter().enumerate() {
        let (value, share) = (with_commas(row.value, 2), percent(row.share));
        lines.push(format!("{}. {}: {value} ({share})", i + 1, row.name));
    }
    let more = "자세한 내용: 첨부된 HTML 리포트와 Excel 파일";
    lines.extend([
        String::new(),
        model.note.clone(),
        String::new(),
        more.to_owned(),
    ]);
    lines.join("\n") + "\n"
}
