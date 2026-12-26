//! A person's caps on jobs in the accounts their jobs are charged to.

use std::collections::{BTreeMap, BTreeSet};

use ct_site::rules::JobAccounts;
use ct_slurm::Reply;
use ct_slurm::order::SiteOrder;
use ct_slurm::read::num;
use ct_text::Json;
use ct_text::json::object;

use super::model::names;

/// A person's caps on jobs in one account their jobs are charged to.
pub(super) struct Account {
    pub(super) name: String,
    /// `MaxJobs`.
    pub(super) running_limit: Option<i64>,
    /// `MaxSubmitJobs`.
    pub(super) submit_limit: Option<i64>,
    /// None where the jobs were not read.
    pub(super) running: Option<i64>,
}

impl Account {
    pub(super) fn to_json(&self) -> Json {
        object([
            ("account", self.name.as_str().into()),
            ("running_limit", self.running_limit.into()),
            ("submit_limit", self.submit_limit.into()),
            ("running", self.running.into()),
        ])
    }
}

/// The caps on a person's jobs in each account they submit as that has one: their own
/// association's, else the nearest account's above it, as Slurm applies them.
pub(super) fn caps(
    associations: &Reply,
    jobs: Option<&Reply>,
    who: &str,
    (rules, order): (&JobAccounts, &SiteOrder),
) -> Vec<Account> {
    let records = associations.records();
    let of_accounts = records.iter().filter(|record| !record.get("user").truthy());
    let of_accounts: BTreeMap<&str, &Json> = of_accounts
        .map(|record| (record.get("account").text(), record))
        .collect();
    let cap = |own: &Json, key: &str| {
        let mut value = num(own.dig(&["max", "jobs", key]));
        let mut above = own.get("account").text();
        let mut seen = BTreeSet::new();
        while value.is_none()
            && seen.insert(above)
            && let Some(account) = of_accounts.get(above)
        {
            value = num(account.dig(&["max", "jobs", key]));
            above = account.get("parent_account").text();
        }
        value
    };
    let running = |account: &str| {
        let jobs = jobs?.records().iter();
        let runs = jobs.filter(|job| {
            job.get("user_name").text() == who
                && job.get("account").text() == account
                && names(job.get("job_state")).any(|state| state == "RUNNING")
        });
        i64::try_from(runs.count()).ok()
    };
    let own = records.iter().filter(|record| {
        record.get("user").text() == who
            && !record.get("partition").truthy()
            && rules.has(record.get("account").text())
    });
    let mut found: Vec<Account> = own
        .filter_map(|record| {
            let (running_limit, submit_limit) = (cap(record, "active"), cap(record, "total"));
            let name = record.get("account").text().to_owned();
            (running_limit.is_some() || submit_limit.is_some()).then(|| Account {
                running: running(&name),
                name,
                running_limit,
                submit_limit,
            })
        })
        .collect();
    found.sort_by_cached_key(|account| order.account(&account.name));
    found
}
