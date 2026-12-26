//! sq's command line.

use ct_cli::{Args, Command, Opt, Said};
use ct_slurm::pools::By;
use ct_slurm::read::ASK_SECONDS;
use ct_slurm::states::{
    NODE_CLASSES, NODE_HELP, REASON_CLASSES, REASON_CODES, REASON_HELP, REASON_TITLE, word,
};
use ct_text::number::parse_int;
use ct_text::text::strip;

use crate::filters::{Filters, Typed};
use crate::jobs::{List, SORT, Sort};
use crate::resources::{Asked, Layout};
use crate::run::MAX_BACKOFF;

const SQUEUE: &str = "use squeue itself for that; sq draws its own tables";

/// The seconds of --interval, None for what is no whole number or too short.
fn interval(text: &str) -> Option<u64> {
    parse_int(text)
        .and_then(|seconds| u64::try_from(seconds).ok())
        .filter(|&seconds| seconds >= ASK_SECONDS)
}

/// The columns of --sort, None where one of them is no column.
fn sort(text: &str) -> Option<Vec<Sort>> {
    let named = text.split(',').map(strip).filter(|name| !name.is_empty());
    let column = |typed: &str| {
        let name = typed.trim_start_matches(['+', '-']).to_lowercase();
        let (_, key) = SORT.into_iter().find(|(own, _)| *own == name)?;
        Some(Sort {
            key,
            largest_first: typed.starts_with('-'),
        })
    };
    named
        .map(column)
        .collect::<Option<Vec<Sort>>>()
        .filter(|columns| !columns.is_empty())
}

/// The state and reason keys under --help, from the vocabulary that classifies.
fn keys() -> String {
    let said = |table, key| word(table, key).unwrap_or_default();
    let mut lines = vec![
        "A node's or a partition's state is one of five, where a flag that closes a node wins:"
            .to_owned(),
    ];
    lines.extend(
        NODE_CLASSES
            .iter()
            .map(|class| format!("  {class:<6} {}", said(NODE_HELP, class))),
    );
    lines.push(
        "  --detail prints Slurm's full state instead, e.g. mixed+drain, idle+not_responding."
            .to_owned(),
    );
    lines.push(String::new());
    lines.push(
        "Pending jobs show Slurm's reason code, in families as job_reason_codes groups them:"
            .to_owned(),
    );
    for family in REASON_CLASSES {
        lines.push(format!(
            "  {:<21} {}",
            said(REASON_TITLE, family),
            said(REASON_CODES, family)
        ));
        lines.push(format!("  {:<21} {}", "", said(REASON_HELP, family)));
    }
    lines.join("\n")
}

/// -a: what the defaults leave out, wherever the command line did not say.
fn everything(args: &mut Args) {
    if args.on("all") {
        args.or_set("queue", "all");
        args.or_set("users", true);
        args.or_set("cpu_nodes", true);
    }
}

fn filters() -> Vec<Opt> {
    let filters = [
        Opt::me("only your jobs"),
        Opt::user("USER", "only these users (comma list; * and ? match)"),
        Opt::valued(&["-p", "--partition"], "PART", "only these partitions")
            .completed("partitions")
            .brief(),
        Opt::valued(
            &["-w", "--nodelist"],
            "NODES",
            "only these nodes (a hostlist like gpu[1-3,8], or globs)",
        )
        .completed("nodes")
        .brief(),
        Opt::valued(
            &["-t", "--states", "--state"],
            "STATES",
            "only these job states (R,PD or running,pending; all includes finished)",
        ),
        Opt::valued(&["-j", "--jobs"], "IDS", "only these job IDs"),
        Opt::valued(&["-A", "--account"], "ACCOUNTS", "only these accounts"),
        Opt::valued(&["-q", "--qos"], "QOS", "only these QoS"),
        Opt::valued(&["-n", "--name"], "NAMES", "only these job names"),
    ];
    filters
        .into_iter()
        .map(|option| option.section("Filters"))
        .collect()
}

fn sections() -> Vec<Opt> {
    let names: Vec<&str> = SORT.iter().map(|(name, _)| *name).collect();
    let names = names.join(", ");
    let sections = [
        Opt::valued(&["--queue"], "WHICH", "the job list: mine (a job filter shows what it selects), all, or none")
            .choices(&["mine", "all", "none"])
            .fallback("all"),
        Opt::all(
            "everything: everyone's jobs (--queue all), USERS, every pool's nodes, and after this cluster \
             each other one its accounting database serves",
        )
        .renamed(&["-Q"]),
        Opt::constant(&["--no-queue"], "queue", "none", "no job list (--queue none)"),
        Opt::switch(
            &["-U", "--users"],
            true,
            "who holds what (each GPU type under a high QoS and a low one), each user's share of the GPUs",
        )
        .fallback(true),
        Opt::switch(&["--teams"], true, "with USERS, each user's team and each team's high QoS quota in use").fallback(true),
        Opt::switch(&["-W", "--why"], false, "why jobs wait: reason families, then Slurm's codes and its words for each").brief(),
        Opt::switch(&["--resources"], true, "the CPU / memory / GPU table"),
        Opt::switch(&["-d", "--detail"], false, "full node states and reasons, and who is behind each pending reason").brief(),
        Opt::switch(&["--group"], true, "pending jobs above running ones, each by pool; then by node and QoS, or the pending by priority (--no-group: job ID order)"),
        Opt::new(
            &["--start"],
            "only the pending jobs, with when Slurm expects each to start (empty: not worked out yet), the first to start first",
        )
        .brief(),
        Opt::valued(
            &["-S", "--sort"],
            "COLUMNS",
            format!("the job list by these columns, a - before one for the largest first, as --sort=-prio ({names})"),
        )
        .checked(format!("list of {names}"), |text| sort(text).is_some()),
        Opt::new(&["-r", "--array"], "each waiting task of a job array on a line of its own"),
        Opt::switch(&["--split"], false, "break each pool into the partitions it is split across"),
    ];
    sections
        .into_iter()
        .map(|option| option.section("Sections"))
        .collect()
}

fn layout() -> Vec<Opt> {
    let every = format!(
        "redraw in place every SEC seconds (at least {ASK_SECONDS}): arrows and PgUp/PgDn move, q stops; while Slurm fails \
         or does not answer, the wait doubles, up to {MAX_BACKOFF}s or SEC if longer"
    );
    let layout = [
        Opt::switch(&["--cpu-nodes"], true, "the nodes of pools without GPUs, not only their totals").fallback(true),
        Opt::valued(
            &["--pool-order"],
            "BY",
            "the pools without GPUs, then the others by their GPUs (gpus: the oldest generation first) or by their \
             nodes' numbers (nodes)",
        )
        .choices(&["gpus", "nodes"])
        .fallback("gpus"),
        Opt::valued(&["--view"], "WHICH", "the resource table: grouped (pools, their nodes), partitions, nodes or gpus")
            .choices(&["grouped", "partitions", "nodes", "gpus"])
            .fallback("grouped"),
        Opt {
            aliases: vec!["--show-partitions"],
            ..Opt::constant(&["-P", "--partitions"], "view", "partitions", "pool totals only (--view partitions)")
                .renamed(&["-T", "--totals"])
                .brief()
        },
        Opt::constant(&["-N", "--nodes", "--show-nodes"], "view", "nodes", "a flat node list, as in sinfo -N (--view nodes)").brief(),
        Opt::constant(
            &["-G", "--gpus"],
            "view",
            "gpus",
            "each GPU of each node: its type, who holds it and for how long, and from the monitoring stack what it does now \
             and who uses it outside Slurm (--view gpus)",
        )
        .brief(),
        Opt::valued(&["--gres"], "NAME", "the generic resource to count (default: the one most nodes have)"),
        Opt::valued(&["-i", "--interval", "--iterate"], "SEC", every)
            .checked(format!("whole number of seconds, at least {ASK_SECONDS}"), |text| interval(text).is_some())
            .brief(),
    ];
    layout
        .into_iter()
        .map(|option| option.section("Layout"))
        .collect()
}

pub fn command() -> Command {
    let json = Opt::json("the model as JSON, for scripts (ignores $SQ_OPTIONS)");
    let options = filters()
        .into_iter()
        .chain(sections())
        .chain(layout())
        .chain([json])
        .collect();
    let notes: Vec<Said> = vec![
        "Defaults: $SQ_OPTIONS is read as if typed before the arguments (export SQ_OPTIONS=\"--no-users -W\"),\n\
         so the command line always has the last word. --json ignores it."
            .into(),
        "A pool's use comes from its nodes, or from its own jobs when it shares nodes with another partition.".into(),
        "A CPU is what Slurm counts as one: a hardware thread where a core has several. A pending\n\
         job's CPUs are those it will get: whole cores, and its GPUs' own (--cpus-per-gpu or the\n\
         partition's DefCpuPerGPU). FREE counts the GPUs a new job can still get, and the CPUs\n\
         a new job without GPUs can: never the cores a GPU node keeps for GPU jobs\n\
         (RestrictedCoresPerGPU)."
            .into(),
        keys().into(),
    ];
    Command {
        summary_ko: "큐, 사용자별 사용 자원, 파티션별 남은 자원".into(),
        env: Some("SQ_OPTIONS"),
        machine: Some("--json"),
        theme_env: Some("SQUEUE_THEME"),
        presets: Some(everything),
        notes,
        refuse: vec![
            ("-o", SQUEUE),
            ("--format", SQUEUE),
            ("-O", SQUEUE),
            ("--Format", SQUEUE),
            ("-l", SQUEUE),
            ("--long", SQUEUE),
            ("--noheader", SQUEUE),
            (
                "--no-jobs",
                "the section switch is now --no-queue (-j/--jobs is squeue's job ID filter)",
            ),
        ],
        ..Command::new(
            "sq",
            "the Slurm queue, who holds what, and what each partition pool has left",
            options,
        )
    }
}

/// What a command line asks sq for.
#[derive(Debug, Clone)]
pub(crate) struct Request {
    args: Args,
    /// None where there is no job list.
    pub(crate) list: Option<List>,
    pub(crate) users: bool,
    pub(crate) teams: bool,
    pub(crate) why: bool,
    pub(crate) detail: bool,
    /// None where there is no resource table.
    pub(crate) resources: Option<Asked>,
    pub(crate) pool_order: By,
    pub(crate) all: bool,
    pub(crate) json: bool,
    pub(crate) wide: bool,
    /// Seconds between two redraws.
    pub(crate) interval: Option<u64>,
}

impl Request {
    pub(crate) fn of(args: Args) -> Self {
        let detail = args.on("detail");
        let queue = args.text("queue").unwrap_or("all");
        let list = List {
            only_mine: queue == "mine",
            group: args.on("group"),
            detail,
            start: args.on("start"),
            sort: args.text("sort").and_then(sort).unwrap_or_default(),
            tasks: args.on("array"),
        };
        let layout = match args.text("view") {
            Some("partitions") => Layout::Partitions,
            Some("nodes") => Layout::Nodes,
            Some("gpus") => Layout::Gpus,
            _ => Layout::Grouped,
        };
        let asked = Asked {
            layout,
            split: args.on("split"),
            detail,
            cpu_nodes: args.on("cpu_nodes"),
        };
        Request {
            list: (queue != "none").then_some(list),
            users: args.on("users"),
            teams: args.on("teams"),
            why: args.on("why"),
            detail,
            resources: args.on("resources").then_some(asked),
            pool_order: match args.text("pool_order") {
                Some("nodes") => By::Nodes,
                _ => By::Gpus,
            },
            all: args.on("all"),
            json: args.on("json"),
            wide: args.on("wide"),
            interval: args.text("interval").and_then(interval),
            args,
        }
    }

    pub(crate) fn gres(&self) -> Option<&str> {
        self.args.text("gres")
    }

    /// Whether the table of GPUs is shown, or everything printed for a script.
    pub(crate) fn wants_live(&self) -> bool {
        self.json
            || self
                .resources
                .is_some_and(|asked| asked.layout == Layout::Gpus)
    }

    pub(crate) fn filters(&self, me: &str) -> Filters {
        let typed = |name| self.args.text(name).unwrap_or_default();
        Filters::new(Typed {
            me: if self.args.on("me") { me } else { "" },
            users: typed("user"),
            partitions: typed("partition"),
            nodes: typed("nodelist"),
            states: typed("states"),
            jobs: typed("jobs"),
            accounts: typed("account"),
            qos: typed("qos"),
            names: typed("name"),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::jobs::SortKey;

    #[test]
    fn sort_takes_columns_and_refuses_others() {
        let columns = sort(" -prio, id").unwrap();
        assert_eq!(
            columns
                .iter()
                .map(|c| (c.key, c.largest_first))
                .collect::<Vec<_>>(),
            [(SortKey::Priority, true), (SortKey::Id, false)]
        );
        assert!(sort("colour").is_none() && sort(",").is_none());
        assert_eq!(
            (interval("2"), interval("1"), interval("x")),
            (Some(2), None, None)
        );
    }
}
