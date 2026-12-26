//! What a node and its BMC say.

use std::net::{TcpStream, ToSocketAddrs as _};
use std::time::Duration;

use ct_sys::exits::Failure;
use ct_sys::proc::{Call, outcome};
use ct_text::text::words;

use super::config::{Bmc, Config};
use super::stop;

const PING_SECONDS: u64 = 2;
const SSH_SECONDS: u64 = 3;
const BMC_SECONDS: u64 = 30;

/// Whether the host at an address answers a ping or a TCP connection to its SSH port. An
/// address no question can be asked of is an error, never a host that does not answer.
pub(super) fn answers(address: &str, port: i64) -> Result<bool, Failure> {
    let wait = PING_SECONDS.to_string();
    let ping = Call::new(
        ["ping", "-c", "1", "-W", &wait, address],
        Duration::from_secs(PING_SECONDS + 3),
    );
    if outcome(ping).status == 0 {
        return Ok(true);
    }
    let label = |label: &str| (1..64).contains(&label.len()) && label.is_ascii();
    let name = address.strip_suffix('.').unwrap_or(address);
    if !name.is_empty() && !name.split('.').all(label) {
        return Err(stop(
            "encoding with 'idna' codec failed (UnicodeError: label empty or too long)",
        ));
    }
    // BUG(port): the config takes any number for a port, and the C library cuts it to 16 bits:
    // nobody answers there, and the SSH check says nothing.
    let port = u16::try_from(port.rem_euclid(1 << 16)).unwrap_or_default();
    // A name nobody knows is a host that does not answer.
    let Ok(places) = (address, port).to_socket_addrs() else {
        return Ok(false);
    };
    let patience = Duration::from_secs(SSH_SECONDS);
    Ok(places
        .into_iter()
        .any(|place| TcpStream::connect_timeout(&place, patience).is_ok()))
}

/// What a BMC is asked of the chassis power.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Ask {
    Status,
    Cycle,
}

/// What ipmitool said to it, an error where it failed. The password goes in its environment,
/// where another variable would win over it and is taken out.
pub(super) fn ask(bmc: &Bmc, config: &Config, ask: Ask) -> Result<String, String> {
    let cipher = config.cipher_suite.to_string();
    let word = match ask {
        Ask::Status => "status",
        Ask::Cycle => "cycle",
    };
    let argv = [
        "ipmitool",
        "-I",
        "lanplus",
        "-C",
        &cipher,
        "-H",
        &bmc.address,
        "-U",
        &bmc.user,
        "-E",
        "chassis",
        "power",
        word,
    ];
    let done = outcome(
        Call::new(argv, Duration::from_secs(BMC_SECONDS))
            .without_env("IPMITOOL_PASSWORD")
            .env("IPMI_PASSWORD", &bmc.password),
    );
    let said = if done.stdout.is_empty() {
        done.stderr
    } else {
        done.stdout
    };
    if done.status == 0 {
        Ok(said)
    } else {
        Err(said)
    }
}

/// The chassis power by `chassis power status` ("Chassis Power is on"), None where it says
/// neither.
pub(super) fn power_on(text: &str) -> Option<bool> {
    match words(&text.to_lowercase()).last().copied() {
        Some("on") => Some(true),
        Some("off") => Some(false),
        _ => None,
    }
}
