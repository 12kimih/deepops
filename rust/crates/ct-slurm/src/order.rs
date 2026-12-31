//! The one sort key of each kind of thing the cluster's lists name. Everything ascends: what
//! stands first in one list stands first in every other, whatever prints it.

use ct_site::facts::{Place, place};
use ct_site::{Site, config, rules};
use ct_text::Json;
use ct_text::text::{Part, natural};

use crate::hosts::hostnames;
use crate::states::JobState;

use crate::states::OUTSIDE_SLURM;
use crate::tables::{GPU_GENERATIONS, GPU_LOOKUP, QOS_ORDER, QOS_TIERS};

/// The place of a GPU type by its generation alone, the oldest first, in it by its model; one the
/// table does not know after them by name, one without a name last.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct GpuRank {
    unnamed: bool,
    generation: usize,
    model: usize,
    name: Vec<Part>,
}

pub fn gpu_rank(gpu_type: &str) -> GpuRank {
    // A type is a site's own name for a card (rtx_8000, 2080_ti): the model is looked for in it.
    let mut name = String::from("_");
    for c in gpu_type.to_lowercase().chars() {
        if c.is_ascii_lowercase() || c.is_ascii_digit() {
            name.push(c);
        } else if !name.ends_with('_') {
            name.push('_');
        }
    }
    name.push('_');
    // One may hold two models: the lookup's order says which it is.
    let found = GPU_LOOKUP
        .iter()
        .find(|model| name.contains(&format!("_{model}_")));
    let known = found.and_then(|found| {
        let mut generations = GPU_GENERATIONS.iter().enumerate();
        generations.find_map(|(generation, models)| {
            let model = models.iter().position(|model| model == found)?;
            Some((generation, model))
        })
    });
    let (generation, model) = known.unwrap_or((GPU_GENERATIONS.len(), 0));
    GpuRank {
        unnamed: gpu_type.is_empty(),
        generation,
        model,
        name: natural(gpu_type),
    }
}

/// The order GPU types have in every list, the site's own (its facts' `gpu_order`, made by
/// [`crate::pools::gpu_types`]).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct GpuOrder(Vec<String>);

/// The place of a GPU type in every list of them, one without a name last.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct GpuPlace {
    unnamed: bool,
    listed: usize,
    rank: GpuRank,
}

impl GpuOrder {
    /// The types the fact lists.
    pub fn of(listed: &Json) -> Self {
        let types = listed.items().iter();
        GpuOrder(types.map(|kind| kind.text().to_owned()).collect())
    }

    /// As the site has it; one it does not name after them, by its generation.
    pub fn place(&self, gpu_type: &str) -> GpuPlace {
        let listed = self.0.iter().position(|listed| listed == gpu_type);
        GpuPlace {
            unnamed: gpu_type.is_empty(),
            listed: listed.unwrap_or(self.0.len()),
            rank: gpu_rank(gpu_type),
        }
    }
}

fn first_word(name: &str) -> &str {
    name.split('_').next().unwrap_or_default()
}

/// The tiers a `QoS` is shown by, the last to be served first.
pub fn qos_tiers() -> &'static [&'static str] {
    QOS_TIERS
}

/// The tier of a `QoS`, by its name's first word; one that says none is a tier of its own.
pub fn qos_tier(name: &str) -> &str {
    let word = first_word(name);
    if QOS_TIERS.contains(&word) {
        word
    } else {
        name
    }
}

/// The place of a `QoS` or a tier among those shown.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct QosPlace {
    unnamed: bool,
    outside: bool,
    /// Its place in the site's order, or that of the last of its tier there.
    listed: usize,
    beside: bool,
    tier: usize,
    name: Vec<Part>,
}

/// By the site's order; one it does not name (another cluster's, a removed one, a tier) follows the
/// last of its tier's there, else stands by its tier's word. A waiting job may name several
/// ("high,low"): it waits with the priority of the highest, and stands right after that one.
pub fn qos_place(name: &str, order: &[String]) -> QosPlace {
    let several = name.contains(',').then(|| name.split(','));
    let highest = several.and_then(|each| each.map(|one| qos_place(one, order)).max());
    if let Some(place) = highest {
        return QosPlace {
            name: natural(name),
            ..place
        };
    }
    let word = first_word(name);
    let tier = QOS_ORDER
        .iter()
        .position(|listed| *listed == word)
        .unwrap_or(QOS_ORDER.len());
    let (listed, beside) = match order.iter().position(|listed| listed == name) {
        Some(place) => (place, false),
        None => (
            order
                .iter()
                .rposition(|listed| first_word(listed) == word)
                .unwrap_or(order.len()),
            true,
        ),
    };
    QosPlace {
        unnamed: name.is_empty(),
        outside: name == OUTSIDE_SLURM,
        listed,
        beside,
        tier,
        name: natural(name),
    }
}

/// Where a job stands among all jobs: by its pool, the first of its nodes, its `QoS`, its user, its
/// number. One that waits has no node yet and stands after its pool's others.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct JobPlace<P> {
    pool: P,
    waits: bool,
    node: Place,
    qos: QosPlace,
    user: String,
    id: Vec<Part>,
}

/// What of a job a list has it by, after its pool. Without a node it waits.
#[derive(Debug, Clone, Copy)]
pub struct Listed<'a> {
    pub hosts: &'a [String],
    pub qos: &'a str,
    pub user: &'a str,
    pub id: &'a str,
}

/// The site's own lists, worked out once at the deploy: its facts' and the rules file's. A name
/// that a list lacks comes after those it has.
#[derive(Debug, Clone, Default)]
pub struct SiteOrder {
    site: Site,
    pools: Vec<String>,
    gpus: GpuOrder,
    qos: Vec<String>,
    accounts: Vec<String>,
}

fn listed(value: &Json) -> Vec<String> {
    let names = value.items().iter();
    names.map(|name| name.text().to_owned()).collect()
}

impl SiteOrder {
    /// The order of this host's site. The rules file is taken as it is, one that is not there or
    /// broken for none: its own readers say what is wrong with it.
    pub fn of(site: &Site) -> Self {
        let rules = config::read(&rules::path()).unwrap_or_default();
        SiteOrder::new(site, &Json::Map(rules))
    }

    /// The order of these facts and this rules file.
    pub fn new(site: &Site, rules: &Json) -> Self {
        SiteOrder {
            pools: listed(site.get("pools")),
            gpus: GpuOrder::of(site.get("gpu_order")),
            qos: listed(rules.get("qos_order")),
            accounts: listed(rules.get("account_order")),
            site: site.clone(),
        }
    }

    /// The same of the facts this host has.
    pub fn load() -> Self {
        SiteOrder::of(&Site::load())
    }

    pub fn host(&self, name: &str) -> Place {
        self.site.host_key(name)
    }

    pub fn gpu_type(&self, name: &str) -> GpuPlace {
        self.gpus.place(name)
    }

    /// A partition: those without GPUs, then by GPU generation or by node number.
    pub fn pool(&self, name: &str) -> Place {
        place(name, &self.pools)
    }

    /// A Slurm account, a team.
    pub fn account(&self, name: &str) -> Place {
        place(name, &self.accounts)
    }

    pub fn qos(&self, name: &str) -> QosPlace {
        qos_place(name, &self.qos)
    }

    /// The `QoS` Slurm counts a waiting job on, of those it was submitted with
    /// (`--qos=high,low`): the one of the highest priority, which it tries first.
    pub fn qos_counted<'n>(&self, names: &'n str) -> &'n str {
        let highest = names.split(',').max_by_key(|name| self.qos(name));
        highest.unwrap_or_default()
    }

    /// The `QoS` the site has, none where it names none: a list of the past shows one that is gone
    /// since as [`crate::states::PAST`].
    pub fn site_qos(&self) -> &[String] {
        &self.qos
    }

    /// The partitions the site has, as [`SiteOrder::site_qos`].
    pub fn site_pools(&self) -> &[String] {
        &self.pools
    }

    /// A job in this pool.
    pub fn job<P>(&self, pool: P, job: Listed<'_>) -> JobPlace<P> {
        let nodes = job.hosts.iter().map(|host| self.host(host));
        JobPlace {
            pool,
            waits: job.hosts.is_empty(),
            node: nodes.min().unwrap_or_else(|| self.host("")),
            qos: self.qos(job.qos),
            user: job.user.to_owned(),
            id: natural(job.id),
        }
    }

    /// The pool a job stands in: the first of those it names.
    pub fn first_pool<'n>(&self, partitions: impl IntoIterator<Item = &'n str>) -> Place {
        let places = partitions.into_iter().map(|name| self.pool(name));
        places.min().unwrap_or_else(|| self.pool(""))
    }

    /// The same, of a job as Slurm's JSON gives it.
    pub fn record(&self, job: &Json) -> JobPlace<Place> {
        let partitions = job.get("partition").text().split(',');
        let pool = self.first_pool(partitions.filter(|name| !name.is_empty()));
        let holds = JobState::of(job.get("job_state")).holds();
        let hosts = if holds {
            hostnames(job.get("nodes").text())
        } else {
            Vec::new()
        };
        let listed = Listed {
            hosts: &hosts,
            qos: job.get("qos").text(),
            user: job.get("user_name").text(),
            id: &job.get("job_id").repr(),
        };
        self.job(pool, listed)
    }
}
