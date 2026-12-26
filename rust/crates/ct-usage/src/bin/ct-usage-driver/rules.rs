//! The rules as a message has them: in Korean, of a person whose login node is elsewhere.

use ct_site::Site;
use ct_site::rules::{load, path};
use ct_slurm::Slurm;
use ct_slurm::read::Once;
use ct_text::Json;
use ct_usage::rules::{Asked, Measured, Row, exit_status, overview};

use super::{Answer, Call};

/// `["overview", USER, UID, PROMETHEUS, LANGUAGE, HERE, NOW]`, by the rules file of the case.
fn every(call: &Call) -> Answer {
    let rules = load(&path()).map_err(|error| error.to_string())?;
    let (site, slurm) = (Site::load(), Slurm::from_env());
    let prometheus = (!call.text(2).is_empty()).then(|| call.prometheus(2));
    let asked = Asked {
        language: call.language(3),
        user: call.text(0),
        uid: u32::try_from(call.whole(1)).map_err(|error| error.to_string())?,
        site: &site,
        rules: &rules,
        prometheus: prometheus.as_ref(),
        slurm: Once::of(&slurm),
        now: call.float(5),
    };
    let measured = if call.at(4).truthy() {
        Measured::Here
    } else {
        Measured::Elsewhere
    };
    let rows = overview(&asked, measured);
    let status = i64::from(exit_status(&rows));
    let rows = rows.iter().map(Row::to_json).collect();
    Ok(Json::List(vec![status.into(), Json::List(rows)]))
}

pub(super) fn answer(name: &str, call: &Call) -> Option<Answer> {
    (name == "overview").then(|| every(call))
}
