//! Numbers as Python writes and reads them.

/// Cuts or keeps a float as an integer; the callers' figures are counts far below 2^63.
#[expect(
    clippy::cast_possible_truncation,
    reason = "as saturates, and no figure here is near the limit"
)]
fn whole(value: f64) -> i64 {
    value as i64
}

/// An integer as a float, as Python's mixed arithmetic makes it.
#[expect(
    clippy::cast_precision_loss,
    reason = "Python's own conversion rounds the same way"
)]
pub fn float(value: i64) -> f64 {
    value as f64
}

/// `repr(value)`: the shortest digits that read back, an exponent below 1e-4 and from 1e16.
pub fn float_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_owned();
    }
    if value.is_infinite() {
        return if value > 0.0 { "inf" } else { "-inf" }.to_owned();
    }
    // As many digits as are needed, then the nearest number of so many: where two are as near,
    // Python takes the even one. Just below a power of two the floats stand twice as close, and
    // the nearest may read as another of them: the shortest stands there. Every power of two
    // that is written without an exponent is exact in so few digits, so this is no matter below.
    let shortest = format!("{value:e}");
    let count = shortest
        .bytes()
        .take_while(|&b| b != b'e')
        .filter(u8::is_ascii_digit)
        .count();
    let nearest = format!("{value:.*e}", count.saturating_sub(1));
    let written = if nearest.parse() == Ok(value) {
        nearest
    } else {
        shortest
    };
    let (digits, exponent) = written.split_once('e').unwrap_or((&written, "0"));
    let exponent: i32 = exponent.parse().unwrap_or(0);
    if value != 0.0 && !(-4..16).contains(&exponent) {
        return format!("{digits}{}", signed_exponent(exponent));
    }
    let places = i32::try_from(count).unwrap_or(1) - 1 - exponent;
    let plain = format!("{value:.*}", usize::try_from(places).unwrap_or(0));
    if plain.contains('.') {
        plain
    } else {
        format!("{plain}.0")
    }
}

fn signed_exponent(exponent: i32) -> String {
    let sign = if exponent < 0 { '-' } else { '+' };
    format!("e{sign}{:02}", exponent.unsigned_abs())
}

/// `f"{value:.{figures}g}"`: so many significant figures, trailing zeros dropped.
pub fn general(value: f64, figures: usize) -> String {
    if !value.is_finite() {
        return float_repr(value);
    }
    let figures = figures.max(1);
    let scientific = format!("{value:.*e}", figures - 1);
    let (digits, exponent) = scientific.split_once('e').unwrap_or((&scientific, "0"));
    let exponent: i32 = exponent.parse().unwrap_or(0);
    let trimmed = |text: &str| {
        if text.contains('.') {
            text.trim_end_matches('0').trim_end_matches('.').to_owned()
        } else {
            text.to_owned()
        }
    };
    let places = i64::try_from(figures).unwrap_or(i64::MAX) - 1 - i64::from(exponent);
    if exponent < -4 || places < 0 {
        return format!("{}{}", trimmed(digits), signed_exponent(exponent));
    }
    trimmed(&format!("{value:.*}", usize::try_from(places).unwrap_or(0)))
}

/// `round(value)`: to the nearest integer, a half to the even one.
pub fn round(value: f64) -> i64 {
    whole(value.round_ties_even())
}

/// `round(value, places)`: through the decimal digits, as Python does it.
pub fn round_to(value: f64, places: usize) -> f64 {
    format!("{value:.places$}").parse().unwrap_or(value)
}

/// `int(value)` of a float: towards zero.
pub fn truncate(value: f64) -> i64 {
    whole(value)
}

/// `math.ceil(value)`.
pub fn ceil(value: f64) -> i64 {
    whole(value.ceil())
}

/// `value // divisor` for integers: rounded down, not towards zero. None for a divisor of 0.
pub fn floor_div(value: i64, divisor: i64) -> Option<i64> {
    let rounded = value.checked_div(divisor)?;
    let exact = value.checked_rem(divisor)? == 0;
    Some(if !exact && (value < 0) != (divisor < 0) {
        rounded - 1
    } else {
        rounded
    })
}

/// `f"{value:,}"`: groups of three digits.
pub fn grouped(value: i64) -> String {
    let digits = value.unsigned_abs().to_string();
    let mut out = String::new();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            out.push(',');
        }
        out.push(c);
    }
    if value < 0 { format!("-{out}") } else { out }
}

/// TEXT without the blanks `int` and `float` take around a number: `str.strip`'s but for the four
/// separators of ASCII (file, group, record, unit), which are part of what is no number.
fn without_blanks(text: &str) -> &str {
    text.trim_matches(|c| crate::chars::is_space(c) && !('\x1c'..='\x1f').contains(&c))
}

/// `int(text)`: white space around it, a sign, digits of any script, single underscores between.
/// None for what Python refuses, and for a number past 64 bits.
pub fn parse_int(text: &str) -> Option<i64> {
    let text = without_blanks(text);
    let (negative, digits) = match text.strip_prefix(['-', '+']) {
        Some(rest) => (text.starts_with('-'), rest),
        None => (false, text),
    };
    let mut value: i64 = 0;
    let mut after_digit = false;
    for c in digits.chars() {
        if c == '_' && after_digit {
            after_digit = false;
            continue;
        }
        let digit = i64::from(crate::chars::decimal(c)?);
        value = value.checked_mul(10)?;
        value = if negative {
            value.checked_sub(digit)?
        } else {
            value.checked_add(digit)?
        };
        after_digit = true;
    }
    after_digit.then_some(value)
}

/// `float(text)`, with digits of any script: None for what Python refuses.
pub fn parse_float(text: &str) -> Option<f64> {
    let text = without_blanks(text);
    if !text.is_ascii() {
        let digit = |c| crate::chars::decimal(c).and_then(|digit| char::from_digit(digit, 10));
        let ascii: Option<String> = text
            .chars()
            .map(|c| if c.is_ascii() { Some(c) } else { digit(c) })
            .collect();
        return parse_float(&ascii?);
    }
    let plain: String = text.chars().filter(|&c| c != '_').collect();
    if plain.len() != text.len() {
        let between = |i: usize| {
            let digit = |c: Option<char>| c.is_some_and(|c| c.is_ascii_digit());
            digit(text.get(..i).and_then(|t| t.chars().next_back()))
                && digit(text.get(i + 1..).and_then(|t| t.chars().next()))
        };
        if !text.match_indices('_').all(|(i, _)| between(i)) {
            return None;
        }
    }
    // Rust reads the same words for infinity and NaN, and refuses the rest Python does.
    plain.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floor_division_rounds_down_for_every_sign() {
        assert_eq!(
            [(-7, 2), (7, -2), (-7, -2), (7, 2)].map(|(a, b)| floor_div(a, b)),
            [Some(-4), Some(-4), Some(3), Some(3)]
        );
        assert_eq!(floor_div(1, 0), None);
    }

    #[test]
    fn a_power_of_two_is_written_as_the_float_it_is() {
        assert_eq!(float_repr(2_f64.powi(-24)), "5.960464477539063e-08");
        for power in -1022..1024 {
            let value = 2_f64.powi(power);
            assert_eq!(float_repr(value).parse(), Ok(value), "2^{power}");
        }
    }

    #[test]
    fn a_float_is_read_in_the_digits_of_any_script() {
        let read = [
            "\u{7c6}",
            "\u{661}_\u{662}.5",
            "1\u{663}e2",
            "\u{661}_",
            "\u{bd}",
        ]
        .map(parse_float);
        assert_eq!(read, [Some(6.0), Some(12.5), Some(1300.0), None, None]);
    }

    #[test]
    fn floats_read_as_python_writes_them() {
        let said = [
            1.0,
            1e16,
            1e-5,
            0.1 + 0.2,
            123_456_789_012_345_680.0,
            219_576_617_163_384.62,
            -0.0,
        ]
        .map(float_repr);
        assert_eq!(
            said,
            [
                "1.0",
                "1e+16",
                "1e-05",
                "0.30000000000000004",
                "1.2345678901234568e+17",
                "219576617163384.62",
                "-0.0"
            ]
        );
    }
}
