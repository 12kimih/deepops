//! Digests, by the names package records and pins have for them.

use std::io::{self, Read};

use aws_lc_rs::digest::{self, Context, SHA1_FOR_LEGACY_USE_ONLY, SHA224, SHA256, SHA384, SHA512};

/// How a digest is made. SHA-1 is here for records written with it, never for a new one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Algorithm {
    Sha1,
    Sha224,
    Sha256,
    Sha384,
    Sha512,
}

impl Algorithm {
    /// The algorithm of a name as Python's hashlib has it: sha256.
    pub fn named(name: &str) -> Option<Self> {
        match name {
            "sha1" => Some(Algorithm::Sha1),
            "sha224" => Some(Algorithm::Sha224),
            "sha256" => Some(Algorithm::Sha256),
            "sha384" => Some(Algorithm::Sha384),
            "sha512" => Some(Algorithm::Sha512),
            _ => None,
        }
    }

    fn own(self) -> &'static digest::Algorithm {
        match self {
            Algorithm::Sha1 => &SHA1_FOR_LEGACY_USE_ONLY,
            Algorithm::Sha224 => &SHA224,
            Algorithm::Sha256 => &SHA256,
            Algorithm::Sha384 => &SHA384,
            Algorithm::Sha512 => &SHA512,
        }
    }
}

/// A digest of what it was given so far.
pub struct Digest(Context);

impl Digest {
    pub fn new(algorithm: Algorithm) -> Self {
        Digest(Context::new(algorithm.own()))
    }

    pub fn update(&mut self, bytes: &[u8]) {
        self.0.update(bytes);
    }

    pub fn bytes(self) -> Vec<u8> {
        self.0.finish().as_ref().to_vec()
    }

    /// The digest as records write it: hexadecimal, lower case.
    pub fn hex(self) -> String {
        const DIGITS: [char; 16] = [
            '0', '1', '2', '3', '4', '5', '6', '7', '8', '9', 'a', 'b', 'c', 'd', 'e', 'f',
        ];
        let half = |nibble: u8| DIGITS.get(usize::from(nibble)).copied().unwrap_or_default();
        self.bytes()
            .into_iter()
            .flat_map(|byte| [half(byte >> 4), half(byte & 0xf)])
            .collect()
    }
}

/// The digest of some bytes, in hexadecimal.
pub fn hex(algorithm: Algorithm, bytes: &[u8]) -> String {
    let mut digest = Digest::new(algorithm);
    digest.update(bytes);
    digest.hex()
}

/// The digest of all a reader gives, in hexadecimal; the whole is never held.
pub fn hex_of(algorithm: Algorithm, mut reader: impl Read) -> io::Result<String> {
    let mut digest = Digest::new(algorithm);
    let mut buffer = vec![0; 1 << 16];
    loop {
        match reader.read(&mut buffer) {
            Ok(0) => return Ok(digest.hex()),
            Ok(count) => digest.update(buffer.get(..count).unwrap_or_default()),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(error),
        }
    }
}
