//! Base64 as LDIF has it (RFC 4648's standard alphabet), read as leniently as Python reads it.

const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

/// Why a text is no base64, in the words of Python's `binascii`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub(crate) enum Error {
    #[error("string argument should contain only ASCII characters")]
    Letters,
    #[error("Incorrect padding")]
    Padding,
    #[error(
        "Invalid base64-encoded string: number of data characters ({0}) cannot be 1 more than a multiple of 4"
    )]
    Length(usize),
}

pub(crate) fn encoded(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let group = chunk
            .iter()
            .chain([&0, &0])
            .take(3)
            .fold(0_usize, |group, &byte| group << 8 | usize::from(byte));
        for place in 0..4 {
            let digit = ALPHABET.get(group >> (18 - 6 * place) & 63);
            let filled = place <= chunk.len();
            out.push(char::from(*digit.filter(|_| filled).unwrap_or(&b'=')));
        }
    }
    out
}

/// The bytes a text stands for. A character that is not of the alphabet is passed over, and
/// what follows a whole padding.
pub(crate) fn decoded(text: &str) -> Result<Vec<u8>, Error> {
    if !text.is_ascii() {
        return Err(Error::Letters);
    }
    let mut out = Vec::with_capacity(text.len());
    let (mut digits, mut group, mut pads) = (0_usize, 0_usize, 0_usize);
    for c in text.bytes() {
        if c == b'=' {
            pads += 1;
            if digits % 4 >= 2 && digits % 4 + pads >= 4 {
                return Ok(out);
            }
            continue;
        }
        let Some(value) = ALPHABET.iter().position(|&own| own == c) else {
            continue;
        };
        pads = 0;
        // Each digit after the first of four completes a byte with those before it.
        group = (group << 6 | value) & 0xfff;
        digits += 1;
        let spare = match digits % 4 {
            2 => 4,
            3 => 2,
            0 => 0,
            _ => continue,
        };
        out.extend(u8::try_from(group >> spare & 0xff));
    }
    match digits % 4 {
        0 => Ok(out),
        1 => Err(Error::Length(digits)),
        _ => Err(Error::Padding),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_written_reads_back() {
        for length in 0..40_u8 {
            let bytes: Vec<u8> = (0..length).map(|n| n.wrapping_mul(97) ^ 0xa5).collect();
            assert_eq!(decoded(&encoded(&bytes)), Ok(bytes));
        }
        assert_eq!(encoded(b"{CRYPT}$6$"), "e0NSWVBUfSQ2JA==");
    }

    #[test]
    fn a_text_cut_short_is_refused_and_blanks_are_passed_over() {
        assert_eq!(decoded("YWxp Y2U="), Ok(b"alice".to_vec()));
        assert_eq!(decoded("YWxpY2U=YWxp"), Ok(b"alice".to_vec()));
        assert_eq!(decoded("YWxpY2U"), Err(Error::Padding));
        assert_eq!(decoded("YWxpY"), Err(Error::Length(5)));
        assert_eq!(decoded("가"), Err(Error::Letters));
    }
}
