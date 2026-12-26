//! The round as it is kept between two steps: which nodes are done, which wait, and the one in
//! progress.

use std::fs;
use std::io;
use std::path::Path;

use ct_prom::textfile::line;
use ct_sys::exits::Failure;
use ct_sys::files::{set_aside, write_atomic};
use ct_sys::{output, time};
use ct_text::Json;
use ct_text::json::{self, Map, Style, dumps, object};
use ct_text::text::of_file;

use super::NAME;
use crate::folders;
use crate::stamp::Stamp;

/// A node taken: asked to reboot, or about to be.
#[derive(Debug, Clone)]
pub(super) struct Taken(Json);

impl Taken {
    /// `held`: whether its diagnosis has a hold on it.
    pub(super) fn new(node: &str, issued: f64, why: &str, held: bool) -> Self {
        Taken(object([
            ("node", node.into()),
            ("issued", issued.into()),
            ("why", why.into()),
            ("held", held.into()),
        ]))
    }

    pub(super) fn node(&self) -> &str {
        self.0.get("node").text()
    }

    /// When it was asked.
    pub(super) fn issued(&self) -> f64 {
        Stamp::read(self.0.get("issued")).map_or(0.0, Stamp::seconds)
    }

    pub(super) fn is_held(&self) -> bool {
        self.0.get("held").truthy()
    }
}

/// Who asks for the state on file.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Reader {
    /// One that only reads: a damaged file is said and left as it is.
    Passing,
    /// One that holds the file's lock, about to write it anew: a damaged one is set aside first.
    Holding,
}

/// The state. It is written back with whatever another version of this program put in it.
#[derive(Debug, Clone, Default)]
pub(super) struct Round(Map);

impl Round {
    /// The state on file, an empty one without a file. A damaged one is no round (the next start
    /// begins one): which node was in progress is not known, so none is asked for beside it.
    pub(super) fn load(path: &Path, reader: Reader) -> Result<Self, Failure> {
        let bytes = match fs::read(path) {
            Ok(bytes) => bytes,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Round::default()),
            Err(error) => return Err(Failure::file(path, error)),
        };
        let text = of_file(bytes).map_err(|error| error.to_string());
        let why = match text.and_then(|text| json::parse(&text).map_err(|why| why.to_string())) {
            Ok(Json::Map(state)) => return Ok(Round(state)),
            Ok(_) => "not a JSON object".to_owned(),
            Err(why) => format!("not JSON ({why})"),
        };
        let aside = match reader {
            Reader::Passing => String::new(),
            Reader::Holding => format!("; set aside as {}", set_aside(path)?.display()),
        };
        output::say(&format!(
            "{NAME}: {}: {why}{aside}, no round is under way",
            path.display()
        ));
        Ok(Round::default())
    }

    pub(super) fn save(&self, path: &Path) -> Result<(), Failure> {
        if let Some(directory) = path.parent().filter(|path| !path.as_os_str().is_empty()) {
            folders::make(directory, 0o777)?;
        }
        write_atomic(path, &self.text(), 0o644)
    }

    /// The state as it is written, and shown.
    pub(super) fn text(&self) -> String {
        let style = Style {
            indent: Some(1),
            sort_keys: true,
            ..Style::default()
        };
        dumps(&Json::Map(self.0.clone()), style) + "\n"
    }

    fn get(&self, key: &str) -> &Json {
        self.0.get(key).unwrap_or(&Json::Null)
    }

    fn set(&mut self, key: &str, value: Json) {
        self.0.insert(key, value);
    }

    fn add(&mut self, key: &str, more: impl IntoIterator<Item = Json>) {
        let mut list = self.get(key).items().to_vec();
        list.extend(more);
        self.set(key, Json::List(list));
    }

    /// The month it is the round of, "" for none.
    pub(super) fn name(&self) -> &str {
        self.get("round").text()
    }

    pub(super) fn has_failed(&self) -> bool {
        self.get("failed").truthy()
    }

    /// Whether a start leaves it as it is. One that a failure stopped is replaced: its node is the
    /// administrators' by now.
    fn is_under_way(&self) -> bool {
        !self.name().is_empty()
            && (self.get("pending").truthy() || self.get("current").truthy())
            && !self.has_failed()
    }

    /// This month's round over these nodes, unless one is still under way; whether it began.
    pub(super) fn start(&mut self, nodes: &[String], now: f64) -> bool {
        if self.is_under_way() {
            return false;
        }
        let empty = || Json::List(Vec::new());
        let month = time::month(time::local(ct_text::number::truncate(now)));
        self.0 = [
            ("round", month.into()),
            ("started", now.into()),
            ("pending", nodes.to_vec().into()),
            ("passed_over", Json::Map(Map::new())),
            ("done", empty()),
            ("up_to_date", empty()),
            ("skipped", empty()),
            ("current", Json::Null),
            ("failed", Json::Null),
        ]
        .into_iter()
        .collect();
        true
    }

    /// The nodes still to be taken, in the round's order.
    pub(super) fn pending(&self) -> Vec<String> {
        let pending = self.get("pending").items().iter();
        pending.map(|node| node.text().to_owned()).collect()
    }

    pub(super) fn current(&self) -> Option<Taken> {
        Some(self.get("current"))
            .filter(|current| current.truthy())
            .map(|current| Taken(current.clone()))
    }

    /// The node a step was about to ask for when it last wrote the state.
    pub(super) fn take_asking(&mut self) -> Option<Taken> {
        let asking = self.0.remove("asking")?;
        asking.truthy().then_some(Taken(asking))
    }

    /// The state with the node a step is about to ask for.
    pub(super) fn asking(&self, taken: &Taken) -> Self {
        let mut state = self.clone();
        state.set("asking", taken.0.clone());
        state
    }

    /// A node has been asked for: it is the one in progress.
    pub(super) fn begin(&mut self, taken: Taken) {
        let mut pending = self.pending();
        if let Some(place) = pending.iter().position(|node| node == taken.node()) {
            pending.remove(place);
        }
        self.set("pending", pending.into());
        self.set("current", taken.0);
    }

    /// The node in progress is updated and back.
    pub(super) fn finish(&mut self, node: &str) {
        self.add("done", [node.into()]);
        self.set("current", Json::Null);
    }

    /// The round stops on a node.
    pub(super) fn fail(&mut self, node: &str, why: &str) {
        let failed = object([("node", node.into()), ("reason", why.into())]);
        self.set("failed", failed);
        self.set("current", Json::Null);
    }

    /// No node is left that can and need be updated: those out of service are skipped, with why.
    pub(super) fn end(&mut self, out: &[(String, String)], level: &[(String, String)]) {
        let skipped = out.iter().map(|(node, why)| {
            object([
                ("node", node.as_str().into()),
                ("reason", why.as_str().into()),
            ])
        });
        self.add("skipped", skipped);
        self.add(
            "up_to_date",
            level.iter().map(|(node, _)| node.as_str().into()),
        );
        self.set("pending", Json::List(Vec::new()));
        self.set("passed_over", Json::Map(Map::new()));
    }

    /// Why each node still pending was not taken this time.
    pub(super) fn pass_over(&mut self, nodes: &[(String, String)]) {
        let nodes = nodes
            .iter()
            .map(|(node, why)| (node.as_str(), why.as_str().into()));
        self.set("passed_over", Json::Map(nodes.collect()));
    }

    /// The textfile's lines; the nodes are those a round updates.
    pub(super) fn metrics(&self, now: f64, nodes: &[String]) -> String {
        let whole = |time: f64| ct_text::number::truncate(time).to_string();
        let started = Stamp::read(self.get("started")).map_or(0, Stamp::whole);
        let count = |key: &str| self.get(key).items().len().to_string();
        let current = self.get("current").get("node").text();
        let one = usize::from(self.get("current").truthy()).to_string();
        let none: [(&str, &str); 0] = [];
        let mut lines = vec![
            line(
                "rolling_updates_round_start_timestamp_seconds",
                &none,
                &started.to_string(),
            ),
            line(
                "rolling_updates_last_success_timestamp_seconds",
                &none,
                &whole(now),
            ),
        ];
        for (state, count) in [
            ("current", one.clone()),
            ("done", count("done")),
            ("pending", count("pending")),
            ("skipped", count("skipped")),
            ("up_to_date", count("up_to_date")),
        ] {
            lines.push(line("rolling_updates_nodes", &[("state", state)], &count));
        }
        let named = |node: &str| line("rolling_updates_node_info", &[("node", node)], "1");
        lines.extend(nodes.iter().map(|node| named(node)));
        let in_state = |node: &str, state| {
            line(
                "rolling_updates_node",
                &[("node", node), ("state", state)],
                "1",
            )
        };
        if one == "1" {
            lines.push(in_state(current, "current"));
        }
        let skipped = self.get("skipped").items().iter();
        lines.extend(skipped.map(|skipped| in_state(skipped.get("node").text(), "skipped")));
        if self.has_failed() {
            let failed = self.get("failed").as_map().into_iter().flatten();
            let labels: Vec<(&str, &str)> =
                failed.map(|(key, value)| (key, value.text())).collect();
            lines.push(line("rolling_updates_failed", &labels, "1"));
        }
        lines.sort_unstable();
        lines.join("\n") + "\n"
    }
}
