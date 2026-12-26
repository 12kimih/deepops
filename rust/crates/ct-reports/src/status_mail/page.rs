//! The status as a page and as plain text.

use super::{Level, Model, Table};
use crate::html::escape;

const STYLE: &str = "
body{font-family:Arial,'Malgun Gothic',sans-serif;background:#f3f5f8;color:#263238;margin:0;padding:20px}
.c{max-width:1100px;margin:auto;background:#fff;padding:28px;border-radius:10px}
h1{color:#123c69}h2{color:#165a92;border-bottom:2px solid #e5edf5;padding-bottom:7px;margin-top:32px}
table{border-collapse:collapse;width:100%;font-size:13px}
th{background:#165a92;color:#fff;padding:8px;text-align:left}
td{border-bottom:1px solid #dce3e8;padding:7px;vertical-align:top}
.b{border-radius:12px;padding:3px 9px;color:#fff;font-weight:bold;font-size:12px}
.ok{background:#2e7d32}.warning{background:#ef6c00}.critical{background:#c62828}.m{color:#607d8b}
";

fn badge(level: Level) -> String {
    format!("<span class='b {}'>{}</span>", level.class(), level.word())
}

/// A table whose cells are escaped already.
fn table(heads: &[&str], rows: &[Vec<String>]) -> String {
    let mut out = "<table><tr>".to_owned();
    for head in heads {
        out.extend(["<th>", &escape(head), "</th>"]);
    }
    out.push_str("</tr>");
    for row in rows {
        out.push_str("<tr>");
        for cell in row {
            out.extend(["<td>", cell, "</td>"]);
        }
        out.push_str("</tr>");
    }
    if rows.is_empty() {
        let count = heads.len().to_string();
        out.extend([
            "<tr><td class='m' colspan='",
            &count,
            "'>데이터 없음</td></tr>",
        ]);
    }
    out + "</table>"
}

pub(super) fn html(model: &Model, title: &str, when: &str, host: &str) -> String {
    let verdict: Vec<Vec<String>> = model
        .verdict
        .iter()
        .map(|said| {
            let detail = escape(&said.detail).replace('\n', "<br>");
            vec![badge(said.level), escape(&said.what), detail]
        })
        .collect();
    let mut out = format!(
        "<html><head><meta charset='utf-8'><style>{STYLE}</style></head><body><div class='c'>\
         <h1>{} 일일 상태 {}</h1><p class='m'>생성 시각: {}</p><h2>종합 판정</h2>{}",
        escape(title),
        badge(model.level),
        escape(when),
        table(&["판정", "항목", "내용"], &verdict)
    );
    if model.info > 0 {
        let count = model.info.to_string();
        out.extend([
            "<p class='m'>참고 수준의 알림 ",
            &count,
            "건은 표시하지 않음</p>",
        ]);
    }
    for Table { title, heads, rows } in &model.tables {
        let rows: Vec<Vec<String>> = rows
            .iter()
            .map(|row| row.iter().map(|cell| escape(cell)).collect())
            .collect();
        out.extend(["<h2>", &escape(title), "</h2>", &table(heads, &rows)]);
    }
    let host = escape(host);
    out + &format!("<p class='m'>deepops status-mail on {host}</p></div></body></html>")
}

pub(super) fn text(model: &Model, title: &str, when: &str) -> String {
    let mut lines = vec![
        format!("{title} 상태: {}", model.level.word()),
        format!("생성 시각: {when}"),
        String::new(),
    ];
    for said in &model.verdict {
        lines.push(format!("- {}: {}", said.level.word(), said.what));
        let detail = ct_text::text::lines(&said.detail);
        lines.extend(detail.into_iter().map(|line| format!("    {line}")));
    }
    lines.join("\n") + "\n"
}
