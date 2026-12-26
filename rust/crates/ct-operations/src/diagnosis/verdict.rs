//! What one run of `dcgmi diag -j` says of the GPUs, or of itself.

use ct_text::Json;
use ct_text::json;
use ct_text::text::repr;

use crate::ended::shown;

/// The statuses dcgmi writes for a result (DCGM dcgmi/Diag.cpp, `HelperDisplayDiagResult`), in
/// that exact spelling. A run passes only when every status is one that does not fail; any other
/// spelling is unread, never a pass.
const FAIL: &str = "Fail";
const NOT_FAILING: [&str; 2] = ["Pass", "Skip"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Verdict {
    Pass,
    /// The tests that failed, in order.
    Fail(Vec<String>),
    /// Why the run says nothing of the GPUs.
    Error(String),
}

/// A test with the statuses of its results.
struct Test<'a> {
    name: String,
    statuses: Vec<&'a Json>,
}

static NO_STATUS: Json = Json::Str(String::new());

/// The tests anywhere in the output. DCGM's documentation shows a category with its tests; its
/// source wraps the categories once more: both are read.
fn tests_in<'a>(data: &'a Json, found: &mut Vec<Test<'a>>) {
    match data {
        Json::Map(map) => {
            let tests = data.get("tests").items().iter();
            for test in tests.filter(|test| test.find("name").is_some()) {
                let results = test.get("results").items().iter();
                let mut statuses: Vec<&Json> = results
                    .filter(|result| matches!(result, Json::Map(_)))
                    .map(|result| result.find("status").unwrap_or(&NO_STATUS))
                    .collect();
                let summary = test.dig(&["test_summary", "status"]);
                statuses.extend(Some(summary).filter(|summary| summary.truthy()));
                found.push(Test {
                    name: shown(test.get("name")),
                    statuses,
                });
            }
            for (_, value) in map.iter().filter(|(key, _)| *key != "tests") {
                tests_in(value, found);
            }
        }
        Json::List(items) => items.iter().for_each(|item| tests_in(item, found)),
        _ => {}
    }
}

/// The error DCGM reports instead of results.
fn runtime_error(data: &Json) -> Option<String> {
    let map = data.as_map()?;
    let own = Some(data.get("runtime_error")).filter(|error| error.truthy());
    own.map(shown)
        .or_else(|| map.iter().find_map(|(_, value)| runtime_error(value)))
}

pub(super) fn verdict(status: i32, output: &str) -> Verdict {
    let said = output.find('{').and_then(|start| output.get(start..));
    let Some(data) = said.and_then(|said| json::parse(said).ok()) else {
        return Verdict::Error(format!("unreadable output (exit {status})"));
    };
    if let Some(error) = runtime_error(&data) {
        return Verdict::Error(error);
    }
    let mut tests = Vec::new();
    tests_in(&data, &mut tests);
    let mut failed: Vec<String> = tests
        .iter()
        .filter(|test| test.statuses.iter().any(|status| status.text() == FAIL))
        .map(|test| test.name.clone())
        .collect();
    if !failed.is_empty() {
        failed.sort_unstable();
        failed.dedup();
        return Verdict::Fail(failed);
    }
    if tests.is_empty() {
        return Verdict::Error(format!("no test results (exit {status})"));
    }
    let mut unread: Vec<String> = tests
        .iter()
        .flat_map(|test| &test.statuses)
        .filter(|status| !status.as_str().is_some_and(|s| NOT_FAILING.contains(&s)))
        .map(|status| status.repr())
        .collect();
    if !unread.is_empty() {
        unread.sort_unstable();
        unread.dedup();
        return Verdict::Error(format!(
            "result status {} is neither a pass nor {} (exit {status})",
            unread.join(", "),
            repr(FAIL)
        ));
    }
    if status != 0 {
        return Verdict::Error(format!("exit {status} without a failed test"));
    }
    Verdict::Pass
}
