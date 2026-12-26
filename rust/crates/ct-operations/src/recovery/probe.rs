//! What a node and its BMC say.

use std::net::{TcpStream, ToSocketAddrs as _};
use std::time::Duration;

use ct_sys::proc::{Call, outcome};
use ct_text::text::words;

use super::config::{Bmc, Config};

const PING_SECONDS: u64 = 2;
const SSH_SECONDS: u64 = 3;
const BMC_SECONDS: u64 = 30;

/// What ping ends with where the host answered, and where it heard nothing. Anything else is a
/// ping that did not ask: none here, no route, a name nobody knows.
const REPLY: i32 = 0;
const NO_REPLY: i32 = 1;

/// What a host says of its operating system.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Answer {
    /// It answers a ping or a TCP connection to its SSH port.
    Alive,
    Silent,
    /// It could not be asked, with why: a live node whose SSH port is closed to this host looks
    /// dead without a ping.
    Unasked(String),
}

/// What the host at an address answers to a ping and to a TCP connection to its SSH port.
pub(super) fn answer(address: &str, port: u16) -> Answer {
    let wait = PING_SECONDS.to_string();
    let ping = Call::new(
        ["ping", "-c", "1", "-W", &wait, address],
        Duration::from_secs(PING_SECONDS + 3),
    );
    let ping = outcome(ping);
    if ping.status == REPLY {
        return Answer::Alive;
    }
    let patience = Duration::from_secs(SSH_SECONDS);
    // BUG(port): a connection refused at once is the node's own kernel answering, and is taken for
    // silence: a node that drops pings and whose sshd is down is cycled as one that is gone.
    let mut places = (address, port).to_socket_addrs().into_iter().flatten();
    if places.any(|place| TcpStream::connect_timeout(&place, patience).is_ok()) {
        return Answer::Alive;
    }
    if ping.status == NO_REPLY {
        return Answer::Silent;
    }
    let ended = format!("ping ended with {}", ping.status);
    let said = [ping.stderr, ping.stdout, ended];
    Answer::Unasked(
        said.into_iter()
            .find(|said| !said.is_empty())
            .unwrap_or_default(),
    )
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
