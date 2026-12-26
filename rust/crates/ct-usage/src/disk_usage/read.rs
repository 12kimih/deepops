//! A person's storage, asked of Prometheus.

use ct_prom::api::{At, Error, Prometheus};
use ct_site::Site;
use ct_text::number::truncate;
use indexmap::IndexMap;

use super::{Exception, Folder, Increase, Part, Sized, Space, Storage};
use crate::disk_report::{Place, exports, series};

/// The questions about one person.
pub(super) struct Asked<'a> {
    pub(super) prometheus: &'a Prometheus,
    /// The labels that pick them.
    pub(super) pick: String,
    pub(super) site: &'a Site,
}

/// The figures of a place, or of a folder there.
type Figures<K> = IndexMap<K, f64>;

impl Asked<'_> {
    fn get(&self, by: &str, metric: &str, more: &str) -> String {
        format!("max by ({by}) ({metric}{{{}{more}}})", self.pick)
    }

    fn places(&self, expression: &str) -> Result<Figures<Place>, Error> {
        let found = series(self.prometheus, expression, ["filesystem"], At::Now)?.into_iter();
        Ok(found
            .map(|((host, [filesystem]), value)| (Place { host, filesystem }, value))
            .collect())
    }

    fn at_places(&self, metric: &str) -> Result<Figures<Place>, Error> {
        self.places(&self.get("host, filesystem", metric, ""))
    }

    fn paths(&self, metric: &str) -> Result<Figures<(Place, String)>, Error> {
        let expression = self.get("host, filesystem, path", metric, "");
        let labels = ["filesystem", "path"];
        let found = series(self.prometheus, &expression, labels, At::Now)?.into_iter();
        Ok(found
            .map(|((host, [filesystem, path]), value)| ((Place { host, filesystem }, path), value))
            .collect())
    }

    /// The places of the figures, in the site's order.
    fn in_order<'f>(&self, places: impl Iterator<Item = &'f Place>) -> Vec<Place> {
        let mut places: Vec<Place> = places.cloned().collect();
        places.sort_by_cached_key(|place| place.order(self.site));
        places.dedup();
        places
    }

    fn space(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Space>, Error> {
        let kind = |metric: &str, kind: &str| {
            let more = format!(", kind=\"{kind}\"");
            self.places(&self.get("host, filesystem", metric, &more))
        };
        let used = self.at_places("disk_quota_used_bytes")?;
        let warn = kind("disk_quota_limit_bytes", "warn")?;
        let hard = kind("disk_quota_limit_bytes", "hard")?;
        let files = self.at_places("disk_quota_used_inodes")?;
        let file_warn = kind("disk_quota_limit_inodes", "warn")?;
        let file_hard = kind("disk_quota_limit_inodes", "hard")?;
        let starts = self.at_places("disk_quota_limit_from_timestamp_seconds")?;
        let factor = self.at_places("disk_quota_exception_factor")?;
        let from = self.at_places("disk_quota_exception_from_timestamp_seconds")?;
        let until = self.at_places("disk_quota_exception_until_timestamp_seconds")?;
        let more = self.at_places("disk_quota_increase_bytes")?;
        let more_until = self.at_places("disk_quota_increase_until_timestamp_seconds")?;
        let row = |place: Place| {
            let of = |figures: &Figures<Place>| figures.get(&place).copied();
            let whole = |figures: &Figures<Place>| of(figures).map(truncate);
            let increase = whole(&more).filter(|bytes| *bytes != 0);
            Some(Space {
                used: of(&used)?,
                warn: of(&warn),
                hard: of(&hard),
                files: of(&files),
                file_warn: of(&file_warn),
                file_hard: of(&file_hard),
                increase: increase.map(|bytes| Increase {
                    bytes,
                    until: whole(&more_until),
                }),
                from: of(&starts).filter(|from| *from != 0.0).map(truncate),
                exception: of(&factor).zip(whole(&from)).zip(whole(&until)).map(
                    |((factor, from), until)| Exception {
                        factor,
                        from,
                        until,
                    },
                ),
                place: name(&place),
            })
        };
        Ok(self
            .in_order(used.keys())
            .into_iter()
            .filter_map(row)
            .collect())
    }

    fn folders(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Folder>, Error> {
        let bytes = self.paths("disk_cleanup_candidate_bytes")?;
        let unused = self.paths("disk_cleanup_candidate_unused_days")?;
        let mut folders: Vec<Folder> = both(&bytes, &unused)
            .map(|key| Folder {
                place: name(&key.0),
                path: key.1.clone(),
                bytes: bytes.get(key).copied().unwrap_or(0.0),
                unused_days: unused.get(key).copied().map_or(0, truncate),
            })
            .collect();
        let worth = |folder: &Folder| folder.bytes * ct_text::number::float(folder.unused_days);
        folders.sort_by(|one, other| {
            let by_worth = worth(other).total_cmp(&worth(one));
            by_worth.then_with(|| one.path.cmp(&other.path))
        });
        Ok(folders)
    }

    fn sizes(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Sized>, Error> {
        let bytes = self.paths("disk_folder_bytes")?;
        let files = self.paths("disk_folder_files")?;
        let mut sizes: Vec<Sized> = both(&bytes, &files)
            .map(|key| Sized {
                place: name(&key.0),
                path: key.1.clone(),
                folders: 0,
                bytes: bytes.get(key).copied().unwrap_or(0.0),
                files: files.get(key).copied().map_or(0, truncate),
            })
            .collect();
        sizes.sort_by(|one, other| {
            let by_size = other.bytes.total_cmp(&one.bytes);
            by_size.then_with(|| one.path.cmp(&other.path))
        });
        let bytes = self.at_places("disk_folder_rest_bytes")?;
        let files = self.at_places("disk_folder_rest_files")?;
        let folders = self.at_places("disk_folder_rest_folders")?;
        let places = bytes.keys().chain(files.keys()).chain(folders.keys());
        sizes.extend(self.in_order(places).into_iter().map(|place| {
            let whole = |of: &Figures<Place>| of.get(&place).copied().map_or(0, truncate);
            Sized {
                place: name(&place),
                path: String::new(),
                folders: whole(&folders),
                bytes: bytes.get(&place).copied().unwrap_or(0.0),
                files: whole(&files),
            }
        }));
        Ok(sizes)
    }

    fn shared(&self, name: &dyn Fn(&Place) -> String) -> Result<Vec<Part>, Error> {
        let by = "host, filesystem, project, part";
        let expression = self.get(by, "disk_quota_project_part_bytes", ", held=\"person\"");
        let labels = ["filesystem", "project", "part"];
        let found = series(self.prometheus, &expression, labels, At::Now)?.into_iter();
        let mut parts: Vec<Part> = found
            .map(|((host, [filesystem, project, part]), bytes)| Part {
                place: name(&Place { host, filesystem }),
                project,
                name: part,
                bytes,
            })
            .collect();
        parts.sort_by(|one, other| {
            let by_size = other.bytes.total_cmp(&one.bytes);
            by_size.then_with(|| (&one.project, &one.name).cmp(&(&other.project, &other.name)))
        });
        Ok(parts)
    }

    pub(super) fn collect(&self, top: usize) -> Result<Storage, Error> {
        let shared = exports(self.prometheus, At::Now)?;
        let name = |place: &Place| place.name(shared.contains(place));
        let scans =
            self.places("max by (host, filesystem) (disk_cleanup_scan_timestamp_seconds)")?;
        let scan = |place: Place| {
            let at = scans.get(&place).copied().map_or(0, truncate);
            (name(&place), at)
        };
        let mut storage = Storage {
            space: self.space(&name)?,
            folders: self.folders(&name)?,
            sizes: self.sizes(&name)?,
            scans: self.in_order(scans.keys()).into_iter().map(scan).collect(),
            shared: self.shared(&name)?,
        };
        storage.folders.truncate(top);
        storage.shared.truncate(top);
        Ok(storage)
    }
}

/// The keys of two figures, those of the first before what the other has more.
fn both<'f, K: std::hash::Hash + Eq>(
    first: &'f Figures<K>,
    other: &'f Figures<K>,
) -> impl Iterator<Item = &'f K> {
    let more = other.keys().filter(|key| !first.contains_key(*key));
    first.keys().chain(more)
}
