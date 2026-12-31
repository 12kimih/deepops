//! `qos`: the `QoS` levels one can submit against, what each may push aside and what pushes it,
//! and how full its shared quota is right now.
//!
//! The model is built from Slurm's replies once; the table draws it and --json prints it, so a
//! script reads the figures a person sees.

mod caps;
mod draw;
mod limits;
mod model;

use std::process::ExitCode;

use ct_cli::{Command, Opt, run_main};
use ct_site::Site;
use ct_site::rules;
use ct_slurm::{Error, Kind, Reply, Slurm};
use ct_sys::exits::{Failure, OK};
use ct_sys::{accounts, output, signals};
use ct_text::json::{Style, dumps};

pub use limits::{JOBS, Limit, MEMORY, person_limits};
use model::{Asks, Model, Replies};

const NOTES: [&str; 5] = [
    "\
A QoS decides three things about a job: where it sits in the queue (Priority), what
it may push aside to start (Preempt), and how many GPUs may be held on it at once,
by a team (Teams) or by the whole QoS (GrpTRES): a limit on the SUM of their running
jobs, not per user. The last is why a job can wait on AssocGrpLicense or QOSGrpGRES
while the cluster looks idle.",
    "\
JOBS appears where a QoS holds CPU jobs (without GPUs) and GPU jobs each to its own
limits, PARTITIONS where a partition takes only some QoS (AllowQos), RUNNING where the
jobs of one person on a QoS are limited, and EXEMPT and GRACE only once a QoS sets them. A narrow terminal goes without some: --json has every
figure.",
    "\
Reading the table:
  RUNNING is how many of your jobs run on the QoS now, of how many of one person's may
  at once. A limit that several QoS share, as said under the table, counts the jobs on
  them all; the next job waits on QOSMaxLicensePerUser or QOSMaxJobsPerUserLimit.
  CPU is what your jobs hold on the QoS now, of what one person's may: the CPUs of the
  jobs without GPUs where the two kinds are told apart, a CPU being a hardware thread.
  A GPU type is what your jobs hold of it, but where your team has a quota on the QoS
  what all its jobs hold of that. 9/- has no limit, -/8 a use that is not known.
  PARTITIONS are those that take the QoS. A partition's own QoS (its QOS=) is no row:
  every job there is held to it, and its limits are listed under the table.
  A QoS with a quota of its own (GrpTRES), a project's, shows what all its jobs hold.
  Under PrivateData=jobs only your own jobs are visible, so usage reads low.
  The ANY column counts GPUs of every type together (gres/gpu=N).
  A limit of 0 is not a full quota: that GPU type may not be used there at all.
  MAX WALL is the longest --time a job on it may ask: its MaxWall, or the partition's
  MaxTime where shorter, unless the QoS holds over it (PartitionTimeLimit). Partitions
  that differ in it have a line each, those with the same figure together.
  PREEMPTS and PREEMPTED BY too are said for each: where jobs without GPUs have
  partitions of their own, a job takes the place of its own kind alone.
  EXEMPT is how long a job runs before it may be preempted; GRACE how long a
  preempted job has, after its signal, to stop before Slurm stops it.
  A job pending on QOSGrpGRES is waiting for its own QoS's quota, not for the cluster.",
    "\
Teams, where an account is a team: the GPUs of each type its running jobs hold on that
QoS against its quota, your own team marked. Jobs on a QoS that has no row there count
against none. A job pending on AssocGrpLicense is waiting for its team's quota.",
    "\
Under the table: each QoS's limits per person, a CPU being a hardware thread (cores
are counted where a core has several), and the caps on your jobs in each account jobs
are charged to: running jobs MaxJobs (a job past it waits on AssocMaxJobsLimit), queued
jobs MaxSubmitJobs (a job past it is refused), your own association's or else the
account's above it.",
];

pub fn command() -> Command {
    let options = vec![
        Opt::me("only the QoS you may submit against"),
        Opt::all("include QoS held by no user"),
        Opt::user("NAME", "answer for someone else instead of you"),
        Opt::switch(
            &["--usage"],
            true,
            "the live usage figures (--no-usage skips the job list)",
        ),
        Opt::json("the model as JSON, for scripts (ignores $QOS_OPTIONS)"),
    ];
    Command {
        env: Some("QOS_OPTIONS"),
        machine: Some("--json"),
        notes: NOTES.map(Into::into).to_vec(),
        theme_env: Some("QOS_THEME"),
        summary_ko: "QoS마다 사용량과 한도, 선점 관계".into(),
        ..Command::new(
            "qos",
            "the QoS levels, how much of each is in use, and which preempts which",
            options,
        )
    }
}

/// A read `qos` can go without: its failure is given back, but a Slurm client that is not here
/// ends the program, as Ctrl-C does.
fn read(slurm: &Slurm, kind: Kind) -> Result<Result<Reply, Error>, Failure> {
    match slurm.load(kind) {
        Err(error @ Error::Missing(_)) => Err(error.into()),
        read => {
            signals::check()?;
            Ok(read)
        }
    }
}

pub fn main(words: Vec<String>) -> ExitCode {
    let slurm = Slurm::from_env();
    run_main("qos", || {
        let site = Site::load();
        let (args, theme) = command().parse(&site, words)?;
        let (qos, associations) = (slurm.load(Kind::Qos)?, slurm.load(Kind::Associations)?);
        // A read of the usage that fails leaves it unknown and says why; one of the partitions or
        // nodes leaves their columns out.
        let (jobs, usage_error) = if args.on("usage") {
            match read(&slurm, Kind::Jobs)? {
                Ok(jobs) => (Some(jobs), None),
                Err(error) => (None, Some(error.to_string())),
            }
        } else {
            (None, None)
        };
        let partitions = read(&slurm, Kind::Partitions)?.ok();
        let nodes = if partitions.is_some() {
            read(&slurm, Kind::Nodes)?.ok()
        } else {
            None
        };
        let partitions = partitions.filter(|_| nodes.is_some());
        let who = args
            .text("user")
            .filter(|name| !name.is_empty())
            .map_or_else(accounts::me, str::to_owned);
        let replies = Replies {
            qos: &qos,
            associations: &associations,
            jobs: jobs.as_ref(),
            partitions: partitions.as_ref(),
            nodes: nodes.as_ref(),
        };
        let asks = Asks {
            who: &who,
            mine_only: args.on("me"),
            show_all: args.on("all"),
            rules: &rules::load(&rules::path()).unwrap_or_default(),
            site: &site,
        };
        let mut model = Model::build(&replies, &asks);
        model.usage_error = usage_error;
        let text = if args.on("json") {
            let style = Style {
                indent: Some(1),
                ..Style::default()
            };
            dumps(&model.to_json(), style) + "\n"
        } else {
            draw::show(&theme, &model)
        };
        output::write(&text)?;
        Ok(OK)
    })
}
