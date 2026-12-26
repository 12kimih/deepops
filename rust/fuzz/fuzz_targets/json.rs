//! What is read is written and read again as the same, and the reader of a list's records keeps
//! what the whole one does.
#![no_main]

use ct_text::Json;
use ct_text::json::{Records, Style, dumps, parse, parse_records};
use libfuzzer_sys::fuzz_target;

const FIELDS: &[&str] = &["job_id", "a"];

/// Whether a NaN is in it, which equals nothing.
fn has_nan(value: &Json) -> bool {
    match value {
        Json::Float(float) => float.is_nan(),
        Json::List(items) => items.iter().any(has_nan),
        Json::Map(map) => map.iter().any(|(_, value)| has_nan(value)),
        _ => false,
    }
}

fn same(one: &Json, other: &Json) {
    if !has_nan(one) {
        assert_eq!(one, other);
    }
}

fuzz_target!(|text: &str| {
    let whole = parse(text);
    let records = Records {
        list: "jobs",
        fields: FIELDS,
    };
    match (&whole, &parse_records(text, records)) {
        (Ok(whole), Ok(some)) => {
            let kept = some.as_map().into_iter().flat_map(|map| map.iter());
            for (key, value) in kept.filter(|(key, _)| *key != "jobs") {
                same(whole.get(key), value);
            }
            let jobs = whole.get("jobs").items();
            for (job, kept) in jobs.iter().zip(some.get("jobs").items()) {
                for field in FIELDS {
                    same(job.get(field), kept.get(field));
                    assert_eq!(job.find(field).is_some(), kept.find(field).is_some());
                }
            }
        }
        (Err(one), Err(other)) => assert_eq!(one, other),
        (one, other) => panic!("one reads it and the other does not: {one:?} {other:?}"),
    }
    let Ok(value) = whole else { return };
    let sorted = Style {
        indent: Some(1),
        sort_keys: true,
        ..Style::default()
    };
    parse(&dumps(&value, sorted)).expect("what is written reads");
    let again = parse(&dumps(&value, Style::default())).expect("what is written reads");
    same(&value, &again);
    let _ = (value.repr(), value.truthy(), value.printable());
});
