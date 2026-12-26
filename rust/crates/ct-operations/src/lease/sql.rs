//! The statements of the lease, and the row they end with. Each statement commits on its own; a
//! take two hosts race for commits on one of them (Galera certifies the row).

use ct_state::hexed;
use ct_text::number;
use ct_text::text::repr;

use super::config::Config;

pub(super) const SCHEMA: [&str; 5] = [
    "CREATE TABLE IF NOT EXISTS hosts (name VARCHAR(255) PRIMARY KEY, place INT NOT NULL, seen DATETIME(3) NOT NULL) ENGINE=InnoDB",
    "CREATE TABLE IF NOT EXISTS lease (id TINYINT PRIMARY KEY, holder VARCHAR(255) NOT NULL, until DATETIME(3) NOT NULL) ENGINE=InnoDB",
    "INSERT IGNORE INTO lease VALUES (1, '', NOW(3))",
    // The host whose services may be running, and until when at the longest.
    "CREATE TABLE IF NOT EXISTS running (id TINYINT PRIMARY KEY, host VARCHAR(255) NOT NULL, until DATETIME(3) NOT NULL) ENGINE=InnoDB",
    "INSERT IGNORE INTO running VALUES (1, '', NOW(3))",
];

/// The holder (hex), the milliseconds its lease has left, and the host whose services may be
/// running (hex).
pub(super) const HELD: &str = "SELECT HEX(holder), GREATEST(TIMESTAMPDIFF(MICROSECOND, NOW(3), lease.until), 0) DIV 1000, HEX(host) FROM lease JOIN running USING (id) WHERE id = 1";

/// One round's statements: this host is alive; it gives the lease up while a host before it is
/// alive, else renews it or takes it when it ran out; writes down, while it holds it, that its
/// services may be running, once no other host's are, and for how many seconds past the lease at
/// the longest; then [`HELD`].
pub(super) fn step(config: &Config, ends: f64) -> String {
    let (me, place, ttl) = (hexed(&config.host), config.place, config.ttl);
    let before = format!(
        "EXISTS (SELECT 1 FROM hosts WHERE place < {place} AND seen > NOW(3) - INTERVAL {ttl} SECOND)"
    );
    [
        format!("REPLACE INTO hosts VALUES ({me}, {place}, NOW(3))"),
        format!(
            "UPDATE lease SET holder = '', until = NOW(3) WHERE id = 1 AND holder = {me} AND {before}"
        ),
        format!(
            "UPDATE lease SET holder = {me}, until = NOW(3) + INTERVAL {ttl} SECOND \
             WHERE id = 1 AND (holder = {me} OR until <= NOW(3)) AND NOT {before}"
        ),
        format!(
            "UPDATE running SET host = {me}, until = NOW(3) + INTERVAL {} SECOND \
             WHERE id = 1 AND (host IN ('', {me}) OR until <= NOW(3)) \
             AND EXISTS (SELECT 1 FROM lease WHERE id = 1 AND holder = {me} AND until > NOW(3))",
            number::truncate(number::float(ttl) + ends)
        ),
        HELD.to_owned(),
    ]
    .join("; ")
}

/// The statement that a host's services are gone.
pub(super) fn ended(host: &str) -> String {
    format!(
        "UPDATE running SET host = '', until = NOW(3) WHERE id = 1 AND host = {}",
        hexed(host)
    )
}

pub(super) fn give_up(host: &str) -> String {
    format!(
        "UPDATE lease SET holder = '', until = NOW(3) WHERE id = 1 AND holder = {}",
        hexed(host)
    )
}

/// Who holds the lease, "" for nobody, and for how many milliseconds yet.
#[derive(Debug, PartialEq, Eq)]
pub(super) struct Held {
    pub(super) holder: String,
    pub(super) left: i64,
    /// The host whose services may be running, "" for none.
    pub(super) running: String,
}

/// An answer that is not the row of [`HELD`].
#[derive(Debug, PartialEq, Eq, thiserror::Error)]
pub(super) enum Unread {
    #[error("list index out of range")]
    NoRow,
    #[error("not enough values to unpack (expected 3, got {0})")]
    Short(usize),
    #[error("too many values to unpack (expected 3)")]
    Long,
    #[error("non-hexadecimal number found in fromhex() arg at position {0}")]
    Hex(usize),
    #[error("the holder's name: {0}")]
    Name(std::str::Utf8Error),
    #[error("invalid literal for int() with base 10: {}", repr(.0))]
    Number(String),
}

/// The last of the rows.
pub(super) fn read(rows: &[Vec<String>]) -> Result<Held, Unread> {
    let row = rows.last().ok_or(Unread::NoRow)?;
    let [holder, left, running] = row.as_slice() else {
        return Err(if row.len() < 3 {
            Unread::Short(row.len())
        } else {
            Unread::Long
        });
    };
    let name = |hex: &str| {
        String::from_utf8(unhexed(hex)?).map_err(|error| Unread::Name(error.utf8_error()))
    };
    let holder = name(holder)?;
    let left = number::parse_int(left).ok_or_else(|| Unread::Number(left.clone()))?;
    let running = name(running)?;
    Ok(Held {
        holder,
        left,
        running,
    })
}

/// The bytes a hexadecimal text stands for, blanks between them passed over (`bytes.fromhex`).
fn unhexed(text: &str) -> Result<Vec<u8>, Unread> {
    let digit = |at: usize, c: Option<char>| {
        c.and_then(|c| c.to_digit(16))
            .and_then(|digit| u8::try_from(digit).ok())
            .ok_or(Unread::Hex(at))
    };
    let mut bytes = Vec::new();
    let mut chars = text.chars().enumerate();
    while let Some((at, c)) = chars.next() {
        if matches!(c, ' ' | '\t'..='\r') {
            continue;
        }
        let high = digit(at, Some(c))?;
        let low = digit(at + 1, chars.next().map(|(_, c)| c))?;
        bytes.push(high << 4 | low);
    }
    Ok(bytes)
}
