//! The one way the cluster's tools send mail: a text, its HTML and any attachments, handed to the
//! site's mail server.
//!
//! A password never goes over a connection that is not encrypted.

mod fold;
mod message;
mod smtp;

use std::fmt;

use ct_site::config::Error as ConfigError;
use ct_text::Json;

pub use message::{Attachment, BadHeader, Mail, mailbox};
pub use smtp::{Refusal, Refused, Reply, SendError, send};

/// How the connection to the server is made private.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Security {
    /// Asked for on a plain connection.
    StartTls,
    /// From the first byte.
    Ssl,
    None,
}

/// The site's mail server.
#[derive(Clone, PartialEq, Eq)]
pub struct Smtp {
    pub host: String,
    pub port: u16,
    pub security: Security,
    /// "" for a server that asks for no login.
    pub user: String,
    password: String,
}

impl fmt::Debug for Smtp {
    /// Without the password.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Smtp")
            .field("host", &self.host)
            .field("port", &self.port)
            .field("security", &self.security)
            .field("user", &self.user)
            .finish_non_exhaustive()
    }
}

impl Smtp {
    /// The server a config's `smtp` names; `place` is the config's path.
    pub fn read(smtp: &Json, place: &str) -> Result<Self, ConfigError> {
        let wrong = |what: &str| ConfigError::Wrong {
            path: place.to_owned(),
            what: what.to_owned(),
        };
        let text = |key: &str| smtp.get(key).text().to_owned();
        let port = smtp
            .get("port")
            .as_int()
            .and_then(|port| u16::try_from(port).ok());
        let Some(port) = port.filter(|_| !text("host").is_empty()) else {
            return Err(wrong("smtp needs host and port"));
        };
        let security = match smtp.get("security").text() {
            "starttls" => Security::StartTls,
            "ssl" => Security::Ssl,
            "none" => Security::None,
            _ => return Err(wrong("smtp.security is one of starttls, ssl, none")),
        };
        let (user, password) = (text("user"), text("password"));
        if !user.is_empty() && password.is_empty() {
            return Err(wrong("smtp.user is set without smtp.password"));
        }
        if !user.is_empty() && security == Security::None {
            return Err(wrong("a login needs smtp.security starttls or ssl"));
        }
        Ok(Smtp {
            host: text("host"),
            port,
            security,
            user,
            password,
        })
    }

    /// Whom a mail is from: the sender a config names, else the server's login.
    pub fn sender<'a>(&'a self, named: &'a str) -> &'a str {
        if named.is_empty() { &self.user } else { named }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ct_text::json::parse;

    #[test]
    fn a_password_is_never_shown() {
        let given =
            r#"{"host": "h", "port": 25, "security": "ssl", "user": "u", "password": "hidden"}"#;
        let smtp = Smtp::read(&parse(given).unwrap(), "x.json").unwrap();
        assert!(!format!("{smtp:?}").contains("hidden"));
    }
}
