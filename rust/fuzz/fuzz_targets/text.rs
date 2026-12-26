//! No text ends the program, and what the functions of a text promise of each other holds.
#![no_main]

use ct_text::{chars, number, text};
use libfuzzer_sys::fuzz_target;

/// A float's own words read as the float.
fn reads_back(value: f64) {
    let again = number::parse_float(&number::float_repr(value)).expect("a float's own words");
    assert!(again == value || value.is_nan(), "{value} {again}");
}

fuzz_target!(|given: (&str, &str, i64, f64)| {
    let (one, other, whole, float) = given;
    assert_eq!(text::strip(one), text::lstrip(text::rstrip(one)));
    for word in text::words(one) {
        assert!(!word.is_empty() && !word.chars().any(chars::is_space));
    }
    let lines: usize = text::lines(one).iter().map(|line| line.len()).sum();
    assert!(lines <= one.len());
    let _ = (text::listed(one), text::repr(one), text::printable(one));
    let _ = (text::natural(one), text::glob_matches(one, other));
    let _ = (
        text::shell_words(one),
        text::of_file(one.as_bytes().to_vec()),
    );
    if !other.is_empty() {
        let (before, after) = text::partition(one, other);
        assert!(before.len() + after.len() <= one.len());
    }
    if let Some(read) = number::parse_int(one) {
        assert_eq!(number::parse_int(&read.to_string()), Some(read));
        let _ = number::grouped(read);
    }
    if let Some(read) = number::parse_float(one) {
        reads_back(read);
        for figures in [1, 6, 17] {
            let _ = number::general(read, figures);
        }
    }
    reads_back(float);
    let _ = (
        number::round(float),
        number::truncate(float),
        number::ceil(float),
    );
    let _ = (number::round_to(float, 3), number::grouped(whole));
    for divisor in [7, -1, 0] {
        let _ = number::floor_div(whole, divisor);
    }
    for c in one.chars() {
        let _ = (chars::columns(c), chars::is_printable(c));
        let _ = (chars::is_word(c), chars::decimal(c));
    }
});
