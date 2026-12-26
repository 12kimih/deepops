//! A certificate's end, read from its DER itself (RFC 5280, section 4.1).

use crate::clock;

const SEQUENCE: u8 = 0x30;
/// The optional version field.
const VERSION: u8 = 0xa0;
const UTC_TIME: u8 = 0x17;
const GENERALIZED_TIME: u8 = 0x18;

/// A file without a certificate this can read the end of.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub(super) enum Error {
    #[error("no certificate")]
    None,
    #[error("not base64: {0}")]
    Base64(String),
    #[error("truncated DER")]
    Truncated,
    #[error("unsupported DER length")]
    Length,
    #[error("not a certificate")]
    NotOne,
    #[error("no validity")]
    NoValidity,
    #[error("not a time (tag {0:#x})")]
    NotATime(u8),
    #[error(
        "'ascii' codec can't decode byte {byte:#x} in position {at}: ordinal not in range(128)"
    )]
    NotAscii { byte: u8, at: usize },
    #[error("invalid literal for int() with base 10: {}", ct_text::text::repr(.0))]
    NoYear(String),
    #[error(transparent)]
    Date(#[from] clock::Error),
}

/// The earliest end of the PEM certificates in a file, in Unix time: a chain's intermediate can
/// lapse before its leaf. One that is damaged is an error, and what is no certificate (a key
/// beside it) is not looked at.
pub(super) fn earliest_not_after(file: &[u8]) -> Result<i64, Error> {
    let ends: Result<Vec<i64>, Error> = blocks(file)
        .into_iter()
        .map(|block| not_after(&base64(block)?))
        .collect();
    ends?.into_iter().min().ok_or(Error::None)
}

/// What stands between the lines that begin and end each certificate.
fn blocks(file: &[u8]) -> Vec<&[u8]> {
    const BEGIN: &[u8] = b"-----BEGIN CERTIFICATE-----";
    const END: &[u8] = b"-----END CERTIFICATE-----";
    let find = |text: &[u8], mark: &[u8]| text.windows(mark.len()).position(|part| part == mark);
    let mut found = Vec::new();
    let mut rest = file;
    while let Some(begin) = find(rest, BEGIN) {
        let after = rest.get(begin + BEGIN.len()..).unwrap_or_default();
        // One byte at least stands between them.
        let Some(end) = after.get(1..).and_then(|text| find(text, END)) else {
            break;
        };
        let (block, tail) = after.split_at(end + 1);
        found.push(block);
        rest = tail.get(END.len()..).unwrap_or_default();
    }
    found
}

/// The bytes of a base64 text, white space in it passed over.
fn base64(text: &[u8]) -> Result<Vec<u8>, Error> {
    let space = |byte: &u8| matches!(byte, b' ' | b'\t'..=b'\r');
    let mut bytes = text.iter().copied().filter(|byte| !space(byte));
    let mut letters = Vec::with_capacity(text.len());
    let mut padding = 0;
    for byte in bytes.by_ref() {
        let value = match byte {
            b'A'..=b'Z' => byte - b'A',
            b'a'..=b'z' => byte - b'a' + 26,
            b'0'..=b'9' => byte - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            b'=' => {
                padding = 1;
                break;
            }
            _ => return Err(Error::Base64("Non-base64 digit found".to_owned())),
        };
        letters.push(value);
    }
    for byte in bytes {
        padding += 1;
        if byte != b'=' || padding > 2 {
            return Err(Error::Base64("Non-base64 digit found".to_owned()));
        }
    }
    let whole = letters.len() - letters.len() % 4;
    let enough = match letters.len() - whole {
        0 => true,
        1 => {
            return Err(Error::Base64(format!(
                "Invalid base64-encoded string: number of data characters ({}) cannot be 1 more than a multiple of 4",
                letters.len()
            )));
        }
        left => left + padding >= 4,
    };
    if !enough {
        return Err(Error::Base64("Incorrect padding".to_owned()));
    }
    let mut out = Vec::with_capacity(letters.len());
    for quad in letters.chunks(4) {
        let mut bits = 0_u32;
        for &letter in quad {
            bits = bits << 6 | u32::from(letter);
        }
        bits <<= 6 * (4 - quad.len());
        let [_, high, middle, low] = bits.to_be_bytes();
        out.extend([high, middle, low].into_iter().take(quad.len() - 1));
    }
    Ok(out)
}

/// One element of DER: its tag, its content, and what follows it.
struct Item<'d> {
    tag: u8,
    content: &'d [u8],
    rest: &'d [u8],
}

fn item(der: &[u8]) -> Result<Item<'_>, Error> {
    let [tag, first, rest @ ..] = der else {
        return Err(Error::Truncated);
    };
    let (length, rest) = if first & 0x80 == 0 {
        (usize::from(*first), rest)
    } else {
        // So many bytes hold the length.
        let count = usize::from(first & 0x7f);
        let bytes = rest.get(..count).filter(|_| (1..=4).contains(&count));
        let length = bytes
            .ok_or(Error::Length)?
            .iter()
            .fold(0, |length, &byte| length << 8 | usize::from(byte));
        (length, rest.get(count..).unwrap_or_default())
    };
    if length > rest.len() {
        return Err(Error::Truncated);
    }
    let (content, rest) = rest.split_at(length);
    Ok(Item {
        tag: *tag,
        content,
        rest,
    })
}

/// A certificate's notAfter: past the optional version, the serial number, the signature and the
/// issuer to the validity, whose second time it is.
fn not_after(der: &[u8]) -> Result<i64, Error> {
    // BUG(port): an element is held to the end of the whole file, not of the one it is in.
    let whole = item(der)?;
    if whole.tag != SEQUENCE {
        return Err(Error::NotOne);
    }
    let signed = item(after(der, &whole))?;
    if signed.tag != SEQUENCE {
        return Err(Error::NotOne);
    }
    let mut field = item(after(der, &signed))?;
    if field.tag == VERSION {
        field = item(field.rest)?;
    }
    for _signature_and_issuer in 0..2 {
        field = item(field.rest)?;
    }
    let validity = item(field.rest)?;
    if validity.tag != SEQUENCE {
        return Err(Error::NoValidity);
    }
    let not_before = item(after(der, &validity))?;
    let end = item(not_before.rest)?;
    time(end.tag, end.content)
}

/// Everything from an element's content on.
fn after<'d>(der: &'d [u8], element: &Item<'_>) -> &'d [u8] {
    der.get(der.len() - element.content.len() - element.rest.len()..)
        .unwrap_or_default()
}

/// A `Time` in Unix seconds: `UTCTime` `YYMMDDHHMMSSZ` (a year below 50 is of this century) or
/// `GeneralizedTime` `YYYYMMDDHHMMSSZ`.
fn time(tag: u8, content: &[u8]) -> Result<i64, Error> {
    if let Some((at, &byte)) = content
        .iter()
        .enumerate()
        .find(|(_, byte)| !byte.is_ascii())
    {
        return Err(Error::NotAscii { byte, at });
    }
    let text: String = content.iter().map(|&byte| char::from(byte)).collect();
    let whole = match tag {
        UTC_TIME => {
            let (year, rest) = text.split_at(text.len().min(2));
            let year =
                ct_text::number::parse_int(year).ok_or_else(|| Error::NoYear(year.to_owned()))?;
            let century = if year < 50 { 2000 } else { 1900 };
            format!("{}{rest}", century + year)
        }
        GENERALIZED_TIME => text,
        _ => return Err(Error::NotATime(tag)),
    };
    Ok(clock::universal(clock::parse(&whole, "%Y%m%d%H%M%SZ")?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn padding_is_needed_and_no_more_than_two() {
        let of = |text: &str| base64(text.as_bytes());
        assert_eq!(of("TWE="), Ok(b"Ma".to_vec()));
        assert_eq!(of("TW Fu\nTQ=="), Ok(b"ManM".to_vec()));
        assert_eq!(
            of("TWE"),
            Err(Error::Base64("Incorrect padding".to_owned()))
        );
        assert!(of("TWE===").is_err() && of("T=WE").is_err() && of("T").is_err());
    }

    #[test]
    fn a_key_beside_a_certificate_is_not_looked_at() {
        let file = b"-----BEGIN KEY-----\nxx\n-----END KEY-----\n";
        assert_eq!(earliest_not_after(file), Err(Error::None));
    }
}
