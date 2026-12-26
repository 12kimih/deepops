//! The textfile.

use ct_prom::textfile::line;
use ct_sys::time;
use ct_text::number::float_repr;
use indexmap::IndexMap;

use super::carry::Counted;
use super::cgroups::{DiskIo, Held, Waited};
use super::scale::{FIELDS, Filesystem, Waiters};
use crate::accounts::Logins;

/// All one run measured.
pub(super) struct Measured {
    pub(super) counted: IndexMap<String, Counted>,
    pub(super) logins: Vec<(i64, DiskIo)>,
    pub(super) pressure: Vec<Waited>,
    pub(super) disks: Vec<Held>,
    pub(super) local: IndexMap<String, Option<Vec<DiskIo>>>,
    pub(super) services: Vec<(String, DiskIo)>,
    pub(super) filesystems: Vec<Filesystem>,
    pub(super) waiters: Option<Waiters>,
}

/// The lines of the file, family by family.
#[derive(Default)]
struct Lines(Vec<String>);

impl Lines {
    fn family(&mut self, name: &str, kind: &str, help: &str) {
        self.0.push(format!("# HELP {name} {help}"));
        self.0.push(format!("# TYPE {name} {kind}"));
    }

    fn row(&mut self, name: &str, labels: &[(&str, &str)], value: &str) {
        self.0.push(line(name, labels, value));
    }

    fn single(&mut self, name: &str, help: &str, value: &str) {
        self.family(name, "gauge", help);
        self.row(name, &[], value);
    }
}

/// A count of the kernel's as a float.
#[expect(
    clippy::cast_precision_loss,
    reason = "Python's own conversion rounds the same way"
)]
fn real(count: u64) -> f64 {
    count as f64
}

/// A series of a login's or a service's disks: the figure, its name and its help.
type DiskFigure = fn(&DiskIo) -> Option<u64>;

const WAITED: &str = "io_usage_slice_pressure_seconds_total";
const COST: &str = "io_usage_login_cost_seconds_total";
const HELD: &str = "io_usage_device_mount";
const SIDES: [&str; 2] = ["read", "written"];

impl Measured {
    pub(super) fn text(&self, logins: &mut Logins) -> String {
        let mut out = Lines::default();
        self.jobs(&mut out, logins);
        let mut slices: Vec<_> = self
            .counted
            .iter()
            .filter(|(_, one)| one.is_login)
            .collect();
        slices.sort_by_key(|&(name, _)| name);
        for (side, at) in SIDES.into_iter().zip(0..) {
            let name = format!("io_usage_login_syscall_{side}_bytes_total");
            out.family(&name, "counter", &format!("Bytes the login's processes {side} through system calls (any filesystem, page cache and pipes included)."));
            for (_, login) in &slices {
                let value = login.figures.get::<usize>(at).copied().unwrap_or(0);
                let user = logins.of(login.uid);
                out.row(&name, &[("user", &user)], &value.to_string());
            }
        }
        self.scale(&mut out);
        self.disks(&mut out, logins);
        out.family(
            WAITED,
            "counter",
            "Time the slice's tasks waited for I/O (io.pressure).",
        );
        for waited in &self.pressure {
            let labels = [("slice", waited.slice.as_str()), ("kind", &waited.kind)];
            out.row(WAITED, &labels, &float_repr(real(waited.total) / 1e6));
        }
        out.single(
            "io_usage_last_success_timestamp_seconds",
            "When io-usage last counted.",
            &time::seconds_now().to_string(),
        );
        out.0.join("\n") + "\n"
    }

    fn jobs(&self, out: &mut Lines, logins: &mut Logins) {
        let mut jobs: Vec<_> = self
            .counted
            .iter()
            .filter(|(_, one)| !one.is_login)
            .collect();
        jobs.sort_by_key(|&(name, _)| name);
        let users: Vec<String> = jobs.iter().map(|(_, job)| logins.of(job.uid)).collect();
        let labels = |place: usize| {
            let (name, job) = jobs.get(place)?;
            let user = users.get(place)?;
            Some([
                ("job_id", job.job_id.as_str()),
                ("cgroup", name.as_str()),
                ("user", user.as_str()),
            ])
        };
        for (at, (name, help)) in [
            ("read_bytes", "Bytes the job's processes read through system calls (rchar/wchar; page cache and pipes included)."),
            ("written_bytes", "Bytes the job's processes written through system calls (rchar/wchar; page cache and pipes included)."),
            ("read_syscalls", "The job's processes' read system calls (syscr): with the bytes, how small its I/Os are."),
            ("written_syscalls", "The job's processes' write system calls (syscw): with the bytes, how small its I/Os are."),
            ("storage_read_bytes", "Bytes the job's processes fetched from storage (read_bytes): page cache misses to a disk or an NFS server, not hits."),
            ("storage_written_bytes", "Bytes the job's processes dirtied for storage (write_bytes less cancelled_write_bytes): page cache misses to a disk or an NFS server, not hits."),
        ]
        .into_iter()
        .enumerate()
        {
            let name = format!("io_usage_job_{name}_total");
            out.family(&name, "counter", help);
            for (place, (_, job)) in jobs.iter().enumerate() {
                let value = job.figures.get(at).copied().unwrap_or(0);
                if let Some(labels) = labels(place) {
                    out.row(&name, &labels, &value.to_string());
                }
            }
        }
        let disks = |name: &str| self.local.get(name).and_then(Option::as_ref);
        let figures: [DiskFigure; 2] = [|disk| disk.read_bytes, |disk| disk.written_bytes];
        for ((side, key), figure) in SIDES.into_iter().zip(["rbytes", "wbytes"]).zip(figures) {
            let name = format!("io_usage_job_local_{side}_bytes_total");
            out.family(
                &name,
                "counter",
                &format!("Bytes the job cgroup {side} on the local disk (io.stat {key})."),
            );
            for (place, (job, _)) in jobs.iter().enumerate() {
                for disk in disks(job).into_iter().flatten() {
                    if let (Some([id, cgroup, user]), Some(value)) = (labels(place), figure(disk)) {
                        let labels = [id, cgroup, user, ("device", &disk.device)];
                        out.row(&name, &labels, &value.to_string());
                    }
                }
            }
        }
        let unmeasured = jobs
            .iter()
            .filter(|(name, _)| disks(name).is_none())
            .count();
        out.single(
            "io_usage_job_local_unmeasured",
            "Job cgroups counted with no io.stat (the io controller off for jobs).",
            &unmeasured.to_string(),
        );
        let unmapped = jobs.iter().filter(|(_, job)| job.job_id.is_empty()).count();
        out.single(
            "io_usage_job_unmapped",
            "Job cgroups counted whose job id Slurm did not give (scontrol listpids).",
            &unmapped.to_string(),
        );
    }

    fn scale(&self, out: &mut Lines) {
        for (at, (_, name, help)) in FIELDS.iter().enumerate() {
            let name = format!("io_usage_scale_{name}_total");
            out.family(
                &name,
                "counter",
                &format!("{help} by this node on the Storage Scale filesystem."),
            );
            for filesystem in &self.filesystems {
                if let Some(Some(value)) = filesystem.counts.get(at) {
                    out.row(
                        &name,
                        &[("filesystem", &filesystem.name)],
                        &value.to_string(),
                    );
                }
            }
        }
        if let Some(waiters) = &self.waiters {
            out.single(
                "io_usage_scale_waiters",
                "Threads of the Storage Scale daemon waiting now (mmdiag --waiters).",
                &waiters.count.to_string(),
            );
            out.single(
                "io_usage_scale_longest_waiter_seconds",
                "How long the longest-waiting thread of the Storage Scale daemon has waited (mmdiag --waiters).",
                &float_repr(waiters.longest),
            );
        }
    }

    /// The logins' and the services' disks, and which disk holds which mount.
    fn disks(&self, out: &mut Lines, logins: &mut Logins) {
        let figures: [(&str, &str, DiskFigure); 4] = [
            ("read_bytes", "rbytes", |disk| disk.read_bytes),
            ("written_bytes", "wbytes", |disk| disk.written_bytes),
            ("read_ios", "rios", |disk| disk.read_ios),
            ("written_ios", "wios", |disk| disk.written_ios),
        ];
        let helps = [
            "Bytes the login's processes read from the disk (io.stat).",
            "Bytes the login's processes wrote to the disk (io.stat).",
            "Reads the login's processes issued to the disk (io.stat).",
            "Writes the login's processes issued to the disk (io.stat).",
        ];
        for ((name, _, figure), help) in figures.into_iter().zip(helps) {
            let name = format!("io_usage_login_{name}_total");
            out.family(&name, "counter", help);
            for (uid, disk) in &self.logins {
                if let Some(value) = figure(disk) {
                    let labels = [("user", logins.of(*uid)), ("device", disk.device.clone())];
                    let labels = labels.each_ref().map(|(key, text)| (*key, text.as_str()));
                    out.row(&name, &labels, &value.to_string());
                }
            }
        }
        out.family(COST, "counter", "Disk time iocost charged the login, by the disk's measured model (io.stat cost.usage).");
        for (uid, disk) in &self.logins {
            if let Some(cost) = disk.cost {
                let user = logins.of(*uid);
                let labels = [("user", user.as_str()), ("device", &disk.device)];
                // Multiplied, not divided as the waits are: the last digit of the two differs.
                out.row(COST, &labels, &float_repr(real(cost) * 1e-6));
            }
        }
        for (name, key, figure) in figures {
            let name = format!("io_usage_service_{name}_total");
            out.family(
                &name,
                "counter",
                &format!(
                    "What a system service did on the disk under a measured mount (io.stat {key})."
                ),
            );
            for (service, disk) in &self.services {
                if let Some(value) = figure(disk) {
                    let labels = [("service", service.as_str()), ("device", &disk.device)];
                    out.row(&name, &labels, &value.to_string());
                }
            }
        }
        out.family(HELD, "gauge", "The local disk under a measured mount (1).");
        for held in &self.disks {
            let labels = [
                ("device", held.device.as_str()),
                ("mountpoint", &held.mount),
            ];
            out.row(HELD, &labels, "1");
        }
    }
}
