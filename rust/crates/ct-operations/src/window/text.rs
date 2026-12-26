//! What people read of a window: the lines of the status channel, in its language, and the
//! messages to those whose jobs it takes.

use ct_text::i18n::Language::{English, Korean};

use super::moment::Moment;

pub(super) fn ahead(title: &str, start: Moment, end: Moment) -> String {
    let (from, to) = (start.day(English), end.day_beside(start, English));
    format!("{title} upcoming: {from}, expected to end {to}")
}

pub(super) fn started(title: &str, start: Moment, end: Moment) -> String {
    let (from, to) = (start.day(English), end.day_beside(start, English));
    format!("{title} started: {from}, expected to end {to}")
}

pub(super) fn extended(title: &str, end: Moment) -> String {
    format!("{title} extended: expected to end {}", end.day(English))
}

pub(super) fn held(title: &str) -> String {
    format!("{title} extended: no end time yet")
}

pub(super) fn called_off(title: &str) -> String {
    format!("{title} cancelled: nothing was done, the cluster is open")
}

pub(super) fn ended(title: &str, now: Moment) -> String {
    format!("{title} ended: {}, the cluster is open", now.day(English))
}

/// "2026-12-09(수) 02:00부터 10:00까지", the end's day too when it is another.
fn span(start: Moment, end: Moment) -> String {
    let (from, to) = (start.day(Korean), end.day_beside(start, Korean));
    format!("{from}부터 {to}까지")
}

fn listed<T: AsRef<str>>(jobs: &[T]) -> String {
    let jobs: Vec<String> = jobs
        .iter()
        .map(|job| format!("`{}`", job.as_ref()))
        .collect();
    jobs.join(", ")
}

/// To a person whose jobs will still run at the start.
pub(super) fn notice(start: Moment, end: Moment, jobs: &[String]) -> String {
    let (span, day, jobs) = (span(start, end), start.day(Korean), listed(jobs));
    format!("점검: {span}\n취소 시각: {day}\n잡: {jobs}")
}

/// To a person whose jobs the start cancelled.
pub(super) fn cancelled(start: Moment, jobs: &[String]) -> String {
    let (day, jobs) = (start.day(Korean), listed(jobs));
    format!("점검 시작: {day}\n취소된 잡: {jobs}")
}

/// To a person whose jobs work under a directory the window moves: where it goes, and what happens
/// to the jobs that run at the start by their limit, and to those still to start. One that ends
/// before the window is not listed: nothing happens to it.
pub(super) fn moved(
    start: Moment,
    end: Moment,
    moves: &[(String, String)],
    running: &[String],
    pending: &[String],
) -> String {
    let paths = moves
        .iter()
        .map(|(old, new)| format!("기존 경로: `{old}`\n새 경로: `{new}`"));
    let mut lines = vec![
        format!("점검: {}", span(start, end)),
        paths.collect::<Vec<_>>().join("\n"),
    ];
    if !running.is_empty() {
        let day = start.day(Korean);
        lines.push(format!("점검 시작 시 실행 중인 잡: {day} 취소"));
        lines.push(format!("- {}", listed(running)));
    }
    if !pending.is_empty() {
        let fate = "대기 중인 잡: 점검 시작 시 실행 중인 경우 취소, 점검 후 기존 경로 사용 불가";
        lines.push(fate.to_owned());
        lines.push(format!("- {}", listed(pending)));
    }
    lines.join("\n")
}
