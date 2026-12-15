"""accounting: which runs in Slurm's accounting were the administrators' maintenance.
Every report that counts usage (the usage bill, the energy ledger) leaves them out by
this one rule and shows them on their own line, so its totals still add up.

A run is maintenance when it ran

- in a maintenance reservation: one named in the settings (the maintenance window's,
  roles/maintenance_window), or any reservation of the period with Slurm's MAINT flag
  (gpu-diag-idle's, an administrator's own), as slurmdbd keeps them; or
- in a partition only administrators may use: RootOnly, or AllowGroups naming only
  administrators' groups (a hidden partition for maintenance work).

    found = maintenance(start, end, admin_groups={"wheel"}, reservations={"maintenance"})
    is_maintenance(job, found)   # job: a record of sacct --json (slurm QUERIES "usage")

Python 3.9 or newer, standard library only.
"""

from dataclasses import dataclass, field

from . import slurm

# The reservation flag that marks maintenance (scontrol(1), Flags=MAINT).
MAINT_FLAG = "MAINT"
# A partition's flag that admits only root's jobs (slurm.conf(5), RootOnly=YES).
ROOT_ONLY_FLAG = "ROOT_ONLY"


@dataclass(frozen=True)
class Maintenance:
    """The reservations and partitions whose runs are maintenance."""

    reservations: frozenset = field(default_factory=frozenset)
    partitions: frozenset = field(default_factory=frozenset)


def _names(text):
    return {n.strip() for n in str(text or "").split(",") if n.strip()}


def maint_reservations(text):
    """The names of the reservations with the MAINT flag in TEXT, the reply of
    `sacctmgr -nP show reservation format=name,flags`."""
    found = set()
    for line in text.splitlines():
        name, _, flags = line.partition("|")
        if name.strip() and MAINT_FLAG in _names(flags):
            found.add(name.strip())
    return found


def admin_partitions(partitions, admin_groups):
    """The names of the PARTITIONS (scontrol --json show partitions records) that only
    root or ADMIN_GROUPS may use."""
    admins = set(admin_groups)
    found = set()
    for p in partitions:
        allowed = _names(((p.get("groups") or {}).get("allowed")))
        if ROOT_ONLY_FLAG in (p.get("flags") or []) or (allowed and allowed <= admins):
            found.add(p.get("name"))
    return found


def maintenance(start, end, admin_groups=(), reservations=(), run=slurm.run):
    """The Maintenance of the period from START to END (dates or ISO times): the
    RESERVATIONS named, those with the MAINT flag Slurm kept for it, and the partitions
    of now only root or ADMIN_GROUPS may use."""
    kept = run(
        "sacctmgr", "-nP", "show", "reservation", "format=name,flags", f"start={start}", f"end={end}"
    )  # fmt: skip
    parts = slurm.parse("partitions", run(*slurm.QUERIES["partitions"][0]))["partitions"]
    return Maintenance(
        reservations=frozenset(set(reservations) | maint_reservations(kept)),
        partitions=frozenset(admin_partitions(parts, admin_groups)),
    )


def is_maintenance(job, found):
    """Whether JOB, a record of sacct --json, ran in one of FOUND's reservations or
    partitions."""
    reservation = (job.get("reservation") or {}).get("name") or ""
    return (
        bool(reservation and reservation in found.reservations)
        or (job.get("partition") or "") in found.partitions
    )
