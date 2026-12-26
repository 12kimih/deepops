//! What the administrators do on the nodes themselves with every job stopped: a driver branch,
//! firmware, a kernel every node reboots into. The run stops every job and calls them; their
//! `works` once it is done is the statement that it is, and opens the cluster.

use ct_site::config::Kind;
use ct_text::Json;
use ct_text::json::Map;
use ct_text::text::strip;

use crate::window::config::check_settings;
use crate::window::run::Run;
use crate::window::state::Edge;
use crate::window::stop::Stop;

pub(super) const KIND: &str = "by_hand";

pub(crate) struct Hand {
    pub(super) what: String,
}

impl Hand {
    pub(super) fn read(work: &Map) -> Result<Self, String> {
        check_settings(work, &[], &[("what", Kind::Text)])?;
        let what = work.get("what").map(Json::text).unwrap_or_default();
        if strip(what).is_empty() {
            return Err("what: what the administrators do, in a few words".to_owned());
        }
        let what = what.to_owned();
        Ok(Hand { what })
    }

    pub(super) fn carry(run: &mut Run<'_>, label: &str) -> Result<(), Stop> {
        run.take("record the administrators' work as done", None)?;
        run.mark(label, Edge::Begin)?;
        run.mark(label, Edge::End)
    }
}
