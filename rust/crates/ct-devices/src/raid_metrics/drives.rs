//! The series of the virtual and the physical drives.

use std::collections::{HashMap, HashSet};

use ct_text::text::{all_digits, partition, strip};
use ct_text::{Json, number};
use indexmap::IndexMap;

use super::rows;
use crate::said::{field, said};
use crate::storcli::{Cache, Properties};
use crate::values::Values;

/// The states of a drive out of its array (storcli's legend).
const FAILED: [&str; 4] = ["Offln", "UBad", "Failed", "UBUnsp"];

/// Each virtual drive of a `/cN show all`, with what it is set to.
pub(super) fn virtual_drives(
    values: &mut Values,
    id: &str,
    data: &Json,
    configured: &IndexMap<String, Properties>,
) {
    let spinning = spinning_groups(data);
    for drive in data.get("VD LIST").items() {
        let place = field(drive, "DG/VD");
        let (group, number) = partition(&place, "/");
        let cache = Cache::of(drive.get("Cache"));
        let set = configured.get(number).cloned().unwrap_or_default();
        values.put(
            "raid_vd_info",
            &[
                ("controller", id),
                ("vd", number),
                ("dg", group),
                ("type", &field(drive, "TYPE")),
                ("state", &field(drive, "State")),
                ("read", cache.read),
                ("write", cache.write),
                ("io", cache.io),
                ("configured_write", &set.write),
                ("device", &set.device),
            ],
            true,
        );
        let own = [("controller", id), ("vd", number)];
        let optimal = drive.get("State").as_str() == Some("Optl");
        values.put("raid_vd_optimal", &own, optimal);
        if !cache.write.is_empty() {
            values.put("raid_vd_write_through", &own, cache.write == "WT");
        }
        if let Some(caches) = drives_cache(&set.disk_cache, spinning.contains(group)) {
            values.put("raid_vd_drives_cache_writes", &own, caches);
        }
    }
}

/// The drive groups that have a hard disk.
fn spinning_groups(data: &Json) -> HashSet<String> {
    let disks = data.get("PD LIST").items().iter();
    disks
        .filter(|disk| disk.get("Med").as_str() == Some("HDD"))
        .map(|disk| said(disk.get("DG")))
        .collect()
}

/// Whether the drives of an array write into their own volatile cache, by storcli's Disk Cache
/// Policy. "Disk's Default" leaves each drive as it ships: a hard disk with its cache on, an SSD
/// perhaps with power-loss protection, of which nothing is said.
fn drives_cache(policy: &str, spinning: bool) -> Option<bool> {
    match policy {
        "Enabled" => Some(true),
        "Disabled" => Some(false),
        "" => None,
        _ => spinning.then_some(true),
    }
}

/// The state fields of each drive, by its slot as the PD LIST has it: "252:0", ":8" without an
/// enclosure.
#[derive(Debug, Default)]
pub(super) struct Details(HashMap<String, Json>);

impl Details {
    /// Whether no drive was read.
    pub(super) fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Takes the drives of a `/cN/eall/sall show all`.
    pub(super) fn add(&mut self, data: Option<&Json>) {
        for (name, about) in data.and_then(Json::as_map).into_iter().flatten() {
            let (Some(slot), Some(about)) = (slot_of(name), about.as_map()) else {
                continue;
            };
            let state = about
                .iter()
                .find(|(key, value)| key.ends_with(" State") && value.as_map().is_some())
                .map_or(Json::Null, |(_, value)| value.clone());
            self.0.insert(slot, state);
        }
    }
}

/// The slot of "Drive /c0/e252/s0 - Detailed Information".
fn slot_of(name: &str) -> Option<String> {
    let path = name
        .strip_prefix("Drive /c")?
        .strip_suffix(" - Detailed Information")?;
    let mut parts = path.split('/');
    let mut part = |letter: &str| {
        let part = parts.next()?;
        part.strip_prefix(letter)
            .filter(|number| all_digits(number))
            .map(str::to_owned)
    };
    part("")?;
    let (enclosure, slot) = match path.matches('/').count() {
        1 => (String::new(), part("s")?),
        2 => (part("e")?, part("s")?),
        _ => return None,
    };
    Some(format!("{enclosure}:{slot}"))
}

/// Each physical drive of a `/cN show all`.
pub(super) fn physical_drives(values: &mut Values, id: &str, data: &Json, details: &Details) {
    for drive in data.get("PD LIST").items() {
        let place = field(drive, "EID:Slt");
        let slot = strip(&place);
        let state = field(drive, "State");
        let (enclosure, number_) = partition(slot, ":");
        let enclosure = if enclosure.is_empty() {
            String::new()
        } else {
            format!("/e{enclosure}")
        };
        values.put(
            "raid_pd_info",
            &[
                ("controller", id),
                ("slot", slot),
                ("drive", &format!("/c{id}{enclosure}/s{number_}")),
                ("dg", &field(drive, "DG")),
                ("state", &state),
                ("media", &field(drive, "Med")),
                ("model", strip(&field(drive, "Model"))),
            ],
            true,
        );
        let own = [("controller", id), ("slot", slot)];
        values.put("raid_pd_failed", &own, FAILED.contains(&state.as_str()));
        values.put("raid_pd_rebuilding", &own, state == "Rbld");
        let about = details.0.get(slot).unwrap_or(&Json::Null);
        for (name, key) in [
            ("raid_pd_media_errors", "Media Error Count"),
            ("raid_pd_other_errors", "Other Error Count"),
            ("raid_pd_predictive_failures", "Predictive Failure Count"),
        ] {
            if let Some(count) = rows::number(about.get(key)) {
                values.put(name, &own, number::truncate(count));
            }
        }
        let alert = about.get("S.M.A.R.T alert flagged by drive");
        if *alert != Json::Null {
            values.put(
                "raid_pd_smart_alert",
                &own,
                said(alert).to_lowercase() == "yes",
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_slot_is_named_with_and_without_an_enclosure() {
        let of = |path: &str| slot_of(&format!("Drive {path} - Detailed Information"));
        assert_eq!(of("/c0/e252/s1").as_deref(), Some("252:1"));
        assert_eq!(of("/c0/s8").as_deref(), Some(":8"));
        assert_eq!(
            (of("/c0"), of("/cx/s1"), of("/c0/s1/e2")),
            (None, None, None)
        );
    }
}
