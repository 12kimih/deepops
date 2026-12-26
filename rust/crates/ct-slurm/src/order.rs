//! The one order GPU types and `QoS` are shown in, whoever's row it is.

use ct_text::Json;
use ct_text::text::{Part, natural};

use crate::states::OUTSIDE_SLURM;
use crate::tables::{GPU_MODELS, QOS_ORDER, QOS_TIERS};

/// The place of a GPU type by its model alone: cards of datacenters and workstations first,
/// then the consumer ones, each the newest first; one the table does not know after them by
/// name, one without a name last.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct GpuRank {
    unnamed: bool,
    group: usize,
    rank: usize,
    name: String,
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
    let known = GPU_MODELS.iter().enumerate().find_map(|(group, models)| {
        let rank = models
            .iter()
            .position(|model| name.contains(&format!("_{model}_")))?;
        Some((group, rank))
    });
    let (group, rank) = known.unwrap_or((GPU_MODELS.len(), 0));
    GpuRank {
        unnamed: gpu_type.is_empty(),
        group,
        rank,
        name: gpu_type.to_owned(),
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

    /// As the site has it; one it does not name after them, by its model.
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

/// The tiers a `QoS` is shown by, the first to be served first.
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
    name: String,
}

/// By the site's order (the first to be served first); one it does not name follows the last
/// of its tier's there, else stands by its tier's word.
pub fn qos_place(name: &str, order: &[String]) -> QosPlace {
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
        name: name.to_owned(),
    }
}

/// A name in natural order, for lists the site gives no order for.
pub fn natural_place(name: &str) -> Vec<Part> {
    natural(name)
}
