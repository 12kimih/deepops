//! Base64 (RFC 4648), as a password goes by it.

const DIGITS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

pub(crate) fn base64(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let byte = |i: usize| chunk.get(i).copied().map_or(0, u32::from);
        let whole = byte(0) << 16 | byte(1) << 8 | byte(2);
        for place in 0..4 {
            let digit = usize::try_from(whole >> (18 - 6 * place) & 0x3f).unwrap_or(0);
            let digit = DIGITS.get(digit).filter(|_| place <= chunk.len());
            out.push(digit.map_or('=', |&digit| char::from(digit)));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_pads_as_it_must() {
        let texts = ["", "a", "ab", "abc", "kim:\u{e4}"];
        let said = texts.map(|text| base64(text.as_bytes()));
        assert_eq!(said, ["", "YQ==", "YWI=", "YWJj", "a2ltOsOk"]);
    }
}
