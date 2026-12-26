//! Random numbers, from the system.

use std::fs::File;
use std::io::Read as _;

use ct_sys::exits::Failure;

/// A number of 128 random bits.
pub(crate) fn random() -> Result<u128, Failure> {
    const SOURCE: &str = "/dev/urandom";
    let mut bytes = [0_u8; 16];
    File::open(SOURCE)
        .and_then(|mut source| source.read_exact(&mut bytes))
        .map_err(|error| Failure::file(SOURCE, error))?;
    Ok(u128::from_be_bytes(bytes))
}
