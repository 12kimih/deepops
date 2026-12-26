//! The systemd units that failed, that something stopped, and that started again by themselves.

use std::sync::LazyLock;

use ct_text::number::{float, parse_int, truncate};
use ct_text::text::{all_digits, lines, partition, words};
use regex::Regex;

use super::Report;
use super::answers::Answers;
use super::config::Config;
use crate::fixed;
use crate::host::filled;
use crate::unit_guard::{BOOT_KINDS, Unit, Units, parse, wanted};

/// How long a unit must have run for its stop to be one, in microseconds: a job of the boot runs
/// seconds.
const STOPPED_AFTER: i64 = 600_000_000;
const STOPPED: &str = "--property=Id,LoadState,ActiveState,Type,RemainAfterExit,ExecStop,ExecStopPost,TriggeredBy,ActiveEnterTimestampMonotonic,InactiveEnterTimestampMonotonic,NRestarts";
static LOGIN_PROMPT: LazyLock<Regex> =
    LazyLock::new(|| fixed(r"^(serial-|container-|console-)?getty(@|[.])"));

/// Each failed unit: systemd's Result (exit-code, signal, timeout, ...) and, in detail, the main
/// process's exit status or signal with it ("exit-code, status 1").
pub(super) fn failed(config: &Config, answers: &mut Answers, report: &mut Report) {
    let list = [
        &config.systemctl,
        "list-units",
        "--state=failed",
        "--all",
        "--plain",
        "--no-legend",
    ];
    let listed = answers.ask(&list, "systemctl").unwrap_or_default();
    let names: Vec<&str> = filled(&listed)
        .into_iter()
        .filter_map(|line| words(line).first().copied())
        .collect();
    if names.is_empty() {
        return;
    }
    let property = "--property=Id,Result,ExecMainCode,ExecMainStatus";
    let mut show = vec![config.systemctl.as_str(), "show", property, "--"];
    show.extend(names);
    let shown = answers.ask(&show, "systemctl show").unwrap_or_default();
    for block in shown.split("\n\n") {
        let of = |name: &str| {
            let fields = lines(block).into_iter().map(|line| partition(line, "="));
            fields
                .rev()
                .find(|(own, _)| *own == name)
                .map(|(_, value)| value)
        };
        let Some(name) = of("Id").filter(|name| !name.is_empty()) else {
            continue;
        };
        let result = of("Result").unwrap_or_default();
        // The CLD_* of waitid(2).
        let how = match of("ExecMainCode") {
            Some("1") => Some("status"),
            Some("2" | "3") => Some("signal"),
            _ => None,
        };
        let detail = match how {
            Some(how) => {
                format!(
                    "{result}, {how} {}",
                    of("ExecMainStatus").unwrap_or_default()
                )
            }
            None => result.to_owned(),
        };
        let labels = [("name", name), ("result", result), ("detail", &detail)];
        report.info("host_evidence_unit_failed_info", &labels);
    }
}

/// The units the host starts at boot.
pub(super) fn of_the_boot(config: &Config, answers: &mut Answers) -> Units {
    let list = [
        &config.systemctl,
        "list-dependencies",
        "--plain",
        "--all",
        "--no-pager",
        "default.target",
    ];
    let listed = answers.ask(&list, "systemctl list-dependencies");
    let names = wanted(&listed.unwrap_or_default(), &BOOT_KINDS);
    if names.is_empty() {
        return Units::new();
    }
    let mut show = vec![
        config.systemctl.as_str(),
        "show",
        "--no-pager",
        STOPPED,
        "--",
    ];
    show.extend(names.iter().map(String::as_str));
    parse(&answers.ask(&show, "systemctl show").unwrap_or_default())
}

/// The units that ran and are now neither running nor failed: something stopped them. Left out
/// are a oneshot that does not stay active or whose stop runs nothing (what it did stays), a
/// service a timer, path or socket starts, and what ran only briefly.
pub(super) fn stopped(units: &Units, report: &mut Report) {
    for (name, _) in units.iter().filter(|(name, unit)| is_stopped(name, unit)) {
        report.info("host_evidence_unit_stopped_info", &[("name", name)]);
    }
}

fn is_stopped(name: &str, unit: &Unit) -> bool {
    // Microseconds since the boot; 0 for never.
    let at = |property| unit.find(property).and_then(parse_int);
    let (Some(began), Some(ended)) = (
        at("ActiveEnterTimestampMonotonic"),
        at("InactiveEnterTimestampMonotonic"),
    ) else {
        return false;
    };
    let ran = began != 0 && ended.saturating_sub(began) >= STOPPED_AFTER;
    if unit.of("LoadState") != "loaded" || unit.of("ActiveState") != "inactive" || !ran {
        return false;
    }
    let oneshot = unit.of("Type") == "oneshot";
    let undone = !unit.of("ExecStop").is_empty() || !unit.of("ExecStopPost").is_empty();
    let left_out = !unit.of("TriggeredBy").is_empty()
        || (oneshot && (unit.of("RemainAfterExit") != "yes" || !undone));
    !(name.ends_with(".service") && left_out)
}

/// The units that run now because they ended by themselves and systemd started them again: when
/// this run began. Neither failed nor stopped, so nothing else names them. Left out are a run
/// that began while the host started, and a login prompt, which ends at each logout.
pub(super) fn restarted(units: &Units, uptime: f64, now: f64, report: &mut Report) {
    for (name, unit) in units {
        if unit.of("ActiveState") != "active" || LOGIN_PROMPT.is_match(name) {
            continue;
        }
        let number =
            |property| parse_int(unit.of(property)).filter(|_| all_digits(unit.of(property)));
        let began = number("ActiveEnterTimestampMonotonic").filter(|began| *began >= STOPPED_AFTER);
        let again = number("NRestarts").is_some_and(|count| count > 0);
        if let Some(began) = began.filter(|_| again) {
            let ago = uptime - float(began) / 1e6;
            let name = [("name", name.as_str())];
            report.put(
                "host_evidence_unit_restarted_timestamp_seconds",
                &name,
                truncate(now - ago),
            );
        }
    }
}
