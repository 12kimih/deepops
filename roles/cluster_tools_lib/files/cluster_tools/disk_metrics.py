"""disk_metrics: what each disk says of its own health, as node_exporter metrics.

    disk-metrics TEXTFILE

A disk judges itself (SMART) and counts its errors and wear, and nothing read either: an
SSD had written seven times what it is made for and said so (NVMe critical warning
"reliability degraded"), and no alert told anyone (2026-12-30). This asks each disk with
smartctl's JSON output and writes:

  disk_health_info{device,serial,model,protocol}  1
  disk_health_passed{device}              1, or 0 when the disk itself says it is failing
                                          (ATA's SMART status; any NVMe critical warning)
  disk_health_wear_ratio{device}          the share of its rated life an SSD has used, by
                                          its own estimate; it may pass 1 (NVMe's
                                          Percentage Used, ATA's Percentage Used Endurance
                                          Indicator)
  disk_health_spare_ratio{device}, disk_health_spare_minimum_ratio{device}
                                          NVMe: the reserve blocks left, and the disk's own
                                          limit under which it calls that critical
  disk_health_read_only{device}           NVMe: 1 when it takes no more writes
  disk_health_media_errors{device}        NVMe: data it could not give back whole
  disk_health_bad_sectors{device,state}   ATA: sectors `reallocated` to the reserve,
                                          `pending` (unreadable until written again) and
                                          `uncorrectable`
  disk_health_written_bytes{device}       NVMe: everything it was given to write
  disk_health_read{device}                0 when the disk did not answer smartctl
  disk_health_last_success_timestamp_seconds

What a disk does not report is left out, never guessed. A volume of a hardware RAID
controller has no SMART of its own and is left out; so are the drives behind one, which
smartctl lists as megaraid: cluster_tools.raid_metrics asks the controller of them. A hard
disk that is spun down is left asleep, and keeps what it said last only as long as it is
awake to say it.

A virtual machine has no disk of its own to ask and no smartctl (software_disk_tools): there
the last line is all.

smartctl's exit status is a set of bits about the disk as much as about the call, so the
answer is judged by its JSON.
"""

import json
import sys
import time

from . import proc, prom
from .cli import run_main
from .exits import CANNOT_RUN, CannotRun
from .files import write_atomic

SMARTCTL = "smartctl"
TIMEOUT = 60  # seconds a disk has to answer: one that is failing is slow
# ATA attributes (ACS-3 leaves them to vendors; these three every vendor numbers alike).
SECTORS = {5: "reallocated", 197: "pending", 198: "uncorrectable"}
ENDURANCE = "Percentage Used Endurance Indicator"
# An NVMe data unit: 1000 blocks of 512 bytes (NVM Express Base Specification, SMART / Health log).
DATA_UNIT = 512000


def virtual(cpuinfo="/proc/cpuinfo"):
    """Whether this is a virtual machine: x86's hypervisor bit, which a guest's CPU shows."""
    with open(cpuinfo, encoding="utf-8", errors="replace") as f:
        flags = next((line for line in f if line.startswith("flags")), "")
    return "hypervisor" in flags.split()


def ask(*args, run=proc.run):
    """smartctl's JSON answer to ARGS, {} when it gave none."""
    try:
        done = run(
            [SMARTCTL, "--json=c", *args], timeout=TIMEOUT, check=False, capture_output=True, text=True
        )
        answer = json.loads(done.stdout)
    except FileNotFoundError:
        raise CannotRun(f"{SMARTCTL} is not installed (software_disk_tools)") from None
    except (proc.TimeoutExpired, ValueError):
        return {}
    return answer if isinstance(answer, dict) else {}


def of_nvme(log):
    """{metric: value} of an NVMe disk's health LOG."""
    out = {}
    for metric, field, unit in (
        ("wear_ratio", "percentage_used", 0.01),
        ("spare_ratio", "available_spare", 0.01),
        ("spare_minimum_ratio", "available_spare_threshold", 0.01),
        ("media_errors", "media_errors", 1),
        ("written_bytes", "data_units_written", DATA_UNIT),
    ):
        if isinstance(log.get(field), int):
            out[metric] = round(log[field] * unit, 2) if unit < 1 else log[field] * unit
    return out


def endurance(answer):
    """The share of its rated life an ATA disk says it has used, or None."""
    for page in (answer.get("ata_device_statistics") or {}).get("pages") or []:
        for row in page.get("table") or []:
            if row.get("name") == ENDURANCE and (row.get("flags") or {}).get("valid"):
                return row["value"] / 100
    return None


def of_disk(device, answer):
    """{prom key: value} of the disk DEVICE by smartctl's ANSWER of it; {} for one without SMART."""

    def key(name, **labels):
        return prom.key(f"disk_health_{name}", device=device, **labels)

    status = answer.get("smart_status") or {}
    if "passed" not in status:
        return {}
    out = {
        key("read"): 1,
        key("passed"): int(status["passed"]),
        key("info", serial=answer.get("serial_number") or "", model=answer.get("model_name") or "",
            protocol=(answer.get("device") or {}).get("protocol") or ""): 1,
    }  # fmt: skip
    out.update(
        (key(name), value)
        for name, value in of_nvme(answer.get("nvme_smart_health_information_log") or {}).items()
    )
    if "nvme" in status:  # which names the warnings only where there is one
        out[key("read_only")] = int(bool(status["nvme"].get("media_read_only")))
    used = endurance(answer)
    if used is not None:
        out[key("wear_ratio")] = used
    for row in (answer.get("ata_smart_attributes") or {}).get("table") or []:
        if row.get("id") in SECTORS:
            out[key("bad_sectors", state=SECTORS[row["id"]])] = row["raw"]["value"]
    return out


def collect(now=None, run=proc.run):
    """{prom key: value} of every disk of this host."""
    now = int(time.time() if now is None else now)
    done = {prom.key("disk_health_last_success_timestamp_seconds"): now}
    if virtual():
        return done
    scan = ask("--scan", run=run)
    if "devices" not in scan and "smartctl" not in scan:
        raise CannotRun(f"{SMARTCTL} --scan gave no list of disks")
    values = done
    for entry in scan.get("devices") or []:
        if "megaraid" in entry["type"]:
            continue
        device = entry["name"].removeprefix("/dev/")
        # Not the type the scan guessed by the name alone: it takes a SATA disk behind a SAS
        # controller for a SCSI one, whose SMART it then does not find.
        answer = ask("-i", "-H", "-A", "-l", "ssd", "-n", "standby", entry["name"], run=run)
        if "device" not in answer:
            values[prom.key("disk_health_read", device=device)] = 0
        values.update(of_disk(device, answer))
    return values


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: disk-metrics TEXTFILE", file=sys.stderr)
        return CANNOT_RUN
    return run_main("disk-metrics", lambda: write_atomic(argv[0], prom.render(collect())))


if __name__ == "__main__":
    sys.exit(main())
