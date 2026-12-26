//! The jobs a window finds, and which of them it stops.

use ct_site::facts::Place;
use ct_slurm::order::{JobPlace, SiteOrder};
use ct_slurm::read::num;
use ct_text::Json;
use ct_text::number::float;
use indexmap::IndexMap;

use super::config::is_under;
use super::moment::Moment;

/// The states of a job that is running or holds its nodes.
const RUNNING: [&str; 3] = ["RUNNING", "SUSPENDED", "COMPLETING"];
/// And of one still to start.
const WAITING: [&str; 1] = ["PENDING"];

/// What a work needs stopped of the jobs.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Need {
    /// Every job.
    All,
    /// Those that work under one of these paths; none for none.
    Under(Vec<String>),
}

impl Need {
    pub(super) fn none() -> Self {
        Need::Under(Vec::new())
    }

    pub(super) fn is_none(&self) -> bool {
        *self == Need::none()
    }

    /// Both together.
    pub(super) fn and(self, other: Need) -> Self {
        match (self, other) {
            (Need::Under(mut one), Need::Under(more)) => {
                one.extend(more);
                one.sort_unstable();
                one.dedup();
                Need::Under(one)
            }
            _ => Need::All,
        }
    }

    pub(super) fn json(&self) -> Json {
        match self {
            Need::All => "all".into(),
            Need::Under(paths) => paths.clone().into(),
        }
    }

    /// " under /a, /b" after such a word, nothing for every job.
    pub(super) fn place(&self, word: &str) -> String {
        match self {
            Need::All => String::new(),
            Need::Under(paths) => format!(" {word} {}", paths.join(", ")),
        }
    }

    /// Whether it covers a job: what Slurm knows of where a job works is its directory, its
    /// script, its output and error files. One that only reads there by a path inside its script
    /// is not known, and not stopped.
    fn covers(&self, job: &Job) -> bool {
        match self {
            Need::All => true,
            Need::Under(roots) => roots.iter().any(|root| job.works_under(root)),
        }
    }
}

/// How a job stands at the start of a window.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Fate {
    /// It runs then, by its limit.
    Cancelled,
    /// It ends before.
    Before,
    /// It is still to start.
    Pending,
}

#[derive(Debug, Clone)]
pub(super) struct Job {
    pub(super) id: String,
    pub(super) user: String,
    states: Vec<String>,
    ends: Option<i64>,
    paths: [String; 4],
    /// Where it stands in every list of jobs.
    place: JobPlace<Place>,
    /// Slurm's record, which names it to Slurm.
    pub(super) record: Json,
}

impl Job {
    pub(super) fn of(record: Json, order: &SiteOrder) -> Self {
        let states = match record.get("job_state") {
            Json::List(states) => states.iter().map(|state| state.text().to_owned()).collect(),
            state => vec![state.text().to_owned()],
        };
        let path = |key: &str| record.get(key).text().to_owned();
        Job {
            id: record.get("job_id").repr(),
            user: record.get("user_name").text().to_owned(),
            states,
            ends: num(record.get("end_time")),
            paths: [
                "current_working_directory",
                "command",
                "standard_output",
                "standard_error",
            ]
            .map(path),
            place: order.record(&record),
            record,
        }
    }

    fn is_in(&self, states: &[&str]) -> bool {
        self.states.iter().any(|own| states.contains(&own.as_str()))
    }

    pub(super) fn is_running(&self) -> bool {
        self.is_in(&RUNNING)
    }

    pub(super) fn works_under(&self, root: &str) -> bool {
        self.paths.iter().any(|path| is_under(path, root))
    }

    /// None for a job that is over.
    pub(super) fn fate(&self, start: Moment) -> Option<Fate> {
        if self.is_running() {
            let before = self.ends.is_some_and(|end| float(end) <= start.0);
            Some(if before {
                Fate::Before
            } else {
                Fate::Cancelled
            })
        } else {
            self.is_in(&WAITING).then_some(Fate::Pending)
        }
    }
}

/// The running jobs a need covers.
pub(super) fn covered<'a>(jobs: &'a [Job], need: &Need) -> Vec<&'a Job> {
    let running = jobs.iter().filter(|job| job.is_running());
    running.filter(|job| need.covers(job)).collect()
}

/// The jobs a window that needs this stopped cancels at its start, by their owners.
pub(super) fn affected<'a>(
    jobs: &'a [Job],
    need: &Need,
    start: Moment,
) -> IndexMap<&'a str, Vec<&'a Job>> {
    let then = covered(jobs, need).into_iter();
    by_owner(then.filter(|job| job.fate(start) == Some(Fate::Cancelled)))
}

pub(super) fn by_owner<'a>(jobs: impl Iterator<Item = &'a Job>) -> IndexMap<&'a str, Vec<&'a Job>> {
    let mut owners: IndexMap<&str, Vec<&Job>> = IndexMap::new();
    for job in jobs {
        owners.entry(&job.user).or_default().push(job);
    }
    owners
}

/// The ids of these jobs as every list has them.
pub(super) fn in_order<'a>(jobs: impl IntoIterator<Item = &'a Job>) -> Vec<String> {
    let mut jobs: Vec<&Job> = jobs.into_iter().collect();
    jobs.sort_by(|one, other| one.place.cmp(&other.place));
    jobs.into_iter().map(|job| job.id.clone()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_need_of_paths_covers_whole_components_alone() {
        let need = Need::Under(vec!["/home/data".to_owned()]);
        let job = |path: &str| {
            let record = ct_text::json::object([
                ("job_state", vec!["RUNNING"].into()),
                ("standard_output", path.into()),
            ]);
            Job::of(record, &SiteOrder::default())
        };
        assert!(need.covers(&job("/home/data")));
        assert!(need.covers(&job("/home/data/x")));
        assert!(!need.covers(&job("/home/data2")));
        assert!(!need.covers(&job("")));
        assert_eq!(need.and(Need::All), Need::All);
    }

    #[test]
    fn the_jobs_of_a_list_stand_by_their_nodes_then_by_their_numbers() {
        let job = |(id, node): (i64, &str)| {
            let record = ct_text::json::object([
                ("job_id", id.into()),
                ("job_state", vec!["RUNNING"].into()),
                ("nodes", node.into()),
            ]);
            Job::of(record, &SiteOrder::default())
        };
        let jobs = [(12, "n1"), (3, "n10"), (101, "n2"), (9, "n1")].map(job);
        assert_eq!(in_order(&jobs), ["9", "12", "101", "3"]);
    }
}
