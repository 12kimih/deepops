//! What a filesystem stands on: a disk that turns, or one that does not.

use std::collections::BTreeSet;

use ct_prom::Prometheus;
use ct_prom::api::{At, Error};
use ct_text::Json;
use indexmap::IndexMap;

/// A disk nobody says the kind of.
pub(super) const OTHER: &str = "other";
const SSD: &str = "SSD";
const HDD: &str = "HDD";

/// A partition's number behind its disk's name.
fn without_number(name: &str) -> &str {
    name.trim_end_matches(|c: char| c.is_ascii_digit())
}

/// Whether a name is one of these words with numbers after each, whole (`nvme0n1`: nvme, n).
fn numbered(name: &str, words: &[&str]) -> bool {
    let mut left = name;
    for word in words {
        let Some(rest) = left.strip_prefix(word) else {
            return false;
        };
        let after = rest.trim_start_matches(|c: char| c.is_ascii_digit());
        if after.len() == rest.len() {
            return false;
        }
        left = after;
    }
    left.is_empty()
}

/// The disk a filesystem's device is on: `/dev/nvme0n1p1` is on nvme0n1, `/dev/sda1` on sda.
pub fn disk_of(device: &str) -> &str {
    let name = device.rsplit_once('/').map_or(device, |(_, name)| name);
    if name.is_empty() {
        return device;
    }
    let bare = without_number(name);
    let partition = bare.len() < name.len();
    if let Some(disk) = bare.strip_suffix('p').filter(|_| partition) {
        let kinds: [&[&str]; 5] = [&["nvme", "n"], &["mmcblk"], &["md"], &["nbd"], &["loop"]];
        if kinds.iter().any(|kind| numbered(disk, kind)) {
            return disk;
        }
    }
    let letters = ["sd", "hd", "vd", "xvd"]
        .iter()
        .find_map(|kind| bare.strip_prefix(kind));
    let lettered = letters
        .is_some_and(|rest| !rest.is_empty() && rest.bytes().all(|byte| byte.is_ascii_lowercase()));
    if partition && lettered { bare } else { name }
}

fn label<'a>(sample: &'a Json, name: &str) -> &'a str {
    sample.dig(&["metric", name]).text()
}

/// The kind of each disk, by its own flag.
pub(super) fn by_disk(disks: &[Json]) -> IndexMap<String, &'static str> {
    let kind = |disk: &Json| match label(disk, "rotational") {
        "0" => SSD,
        "1" => HDD,
        _ => OTHER,
    };
    disks
        .iter()
        .map(|disk| (label(disk, "device").to_owned(), kind(disk)))
        .collect()
}

/// The kind of each volume of a RAID controller, by its drives: HDD where one is.
pub(super) fn raid_media(
    prometheus: &Prometheus,
    at: At,
) -> Result<IndexMap<String, &'static str>, Error> {
    let group =
        |sample: &Json| [label(sample, "controller"), label(sample, "dg")].map(str::to_owned);
    let mut drives: IndexMap<[String; 2], BTreeSet<String>> = IndexMap::new();
    for drive in prometheus.query("max by (controller, dg, media) (raid_pd_info)", at)? {
        let media = drives.entry(group(&drive)).or_default();
        media.insert(label(&drive, "media").to_owned());
    }
    let mut out = IndexMap::new();
    for volume in prometheus.query("max by (controller, dg, device) (raid_vd_info)", at)? {
        let device = label(&volume, "device");
        let Some(media) = drives.get(&group(&volume)).filter(|_| !device.is_empty()) else {
            continue;
        };
        if media.iter().all(|media| media == SSD || media == HDD) {
            let name = device.rsplit_once('/').map_or(device, |(_, name)| name);
            let kind = if media.contains(HDD) { HDD } else { SSD };
            out.insert(name.to_owned(), kind);
        }
    }
    Ok(out)
}
