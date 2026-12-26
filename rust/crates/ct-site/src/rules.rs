//! The rules people meet, as data, and the file of their thresholds every node has.

use std::env;

use ct_text::Json;
use ct_text::json::Map;

use crate::config::{self, Error, Keys};
pub use crate::tables::{BARRED, GROUPS, MUST_STOP, NEAR, RULE, RULE_STATES, RULES};
use crate::tables::{RULES_KEYS, RULES_OPTIONAL, RULES_PATH, RULES_RETIRED};

/// The variable that names another rules file.
const PATH_ENV: &str = "CLUSTER_TOOLS_USAGE_CONFIG";

/// One rule: what it is about, who acts on it and where a person reads of it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Rule {
    pub id: &'static str,
    /// The glossary's word for it, in Korean.
    pub title: &'static str,
    /// Its steps: notice, cancel, end, hold, purge, limit, refuse.
    pub action: &'static str,
    pub enforcer: &'static str,
    /// The settings its thresholds come from.
    pub settings: &'static [&'static str],
    /// The command that shows the detail.
    pub check: &'static str,
    /// Its place in the user docs.
    pub anchor: &'static str,
    /// What it is about, one of [`GROUPS`].
    pub group: &'static str,
}

/// The rule of an id.
pub fn by_id(id: &str) -> Option<&'static Rule> {
    RULES.iter().find(|rule| rule.id == id)
}

/// The rules file this host's tools read.
pub fn path() -> String {
    env::var(PATH_ENV).unwrap_or_else(|_| RULES_PATH.to_owned())
}

/// The rules file, checked.
pub fn load(path: &str) -> Result<Map, Error> {
    config::require(
        path,
        Keys {
            needed: RULES_KEYS,
            optional: RULES_OPTIONAL,
            retired: RULES_RETIRED,
        },
    )
}

/// The accounts people's jobs are charged to, from the rules file; none named, every account.
#[derive(Debug, Clone, Default)]
pub struct JobAccounts(Vec<String>);

impl JobAccounts {
    pub fn of(rules: &Map) -> Self {
        let listed = rules.get("job_accounts").map(Json::items);
        let listed = listed.unwrap_or_default().iter();
        JobAccounts(listed.map(|name| name.text().to_owned()).collect())
    }

    /// Whether people's jobs are charged to an account: an administrators' own is no subject of
    /// what `qos` and `usage` tell a person.
    pub fn has(&self, name: &str) -> bool {
        self.0.is_empty() || self.0.iter().any(|own| own == name)
    }
}
