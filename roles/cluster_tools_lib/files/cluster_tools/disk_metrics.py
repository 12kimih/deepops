"""disk_metrics: what each disk says of its own health, as node_exporter metrics.

    disk-metrics TEXTFILE [--raid]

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
controller has no SMART of its own and is left out. The drives behind the controller, which
smartctl lists as megaraid, are asked with --raid: where cluster_tools.raid_metrics does not
ask the controller of them, nobody else would, and one that is in no volume has not even a
device in Linux. Their `device` is what smartctl takes: "bus/0 -d megaraid,3". A hard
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
# What smartctl says of a controller's volume it knows by its vendor, and does not open (its
# os_linux.cpp): "DELL or MegaRaid controller, please try adding '-d megaraid,N'".
VOLUME = "controller, please try adding '-d "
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


def volume(answer):
    """Whether ANSWER is of a RAID controller's volume, which smartctl refused to ask: the
    drives are behind it."""
    messages = (answer.get("smartctl") or {}).get("messages") or []
    return any(VOLUME in (message.get("string") or "") for message in messages)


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
    status = answer.get("smart_status") or {}
    if "passed" not in status:
        return {}
    told = {"read": 1, "passed": int(status["passed"])}
    told.update(of_nvme(answer.get("nvme_smart_health_information_log") or {}))
    if "nvme" in status:  # which names the warnings only where there is one
        told["read_only"] = int(bool(status["nvme"].get("media_read_only")))
    used = endurance(answer)
    if used is not None:
        told["wear_ratio"] = used
    out = {prom.key(f"disk_health_{name}", device=device): value for name, value in told.items()}
    serial, model = (answer.get(field) or "" for field in ("serial_number", "model_name"))
    protocol = (answer.get("device") or {}).get("protocol") or ""
    out[prom.key("disk_health_info", device=device, serial=serial, model=model, protocol=protocol)] = 1
    for row in (answer.get("ata_smart_attributes") or {}).get("table") or []:
        if row.get("id") in SECTORS:
            state = SECTORS[row["id"]]
            out[prom.key("disk_health_bad_sectors", device=device, state=state)] = row["raw"]["value"]
    return out


def collect(now=None, run=proc.run, raid=False):
    """{prom key: value} of every disk of this host, those behind a RAID controller with RAID."""
    now = int(time.time() if now is None else now)
    done = {prom.key("disk_health_last_success_timestamp_seconds"): now}
    if virtual():
        return done
    scan = ask("--scan", run=run)
    if "devices" not in scan and "smartctl" not in scan:
        raise CannotRun(f"{SMARTCTL} --scan gave no list of disks")
    values = done
    for entry in scan.get("devices") or []:
        behind = ["-d", entry["type"]] if "megaraid" in entry["type"] else []
        if behind and not raid:
            continue
        device = " ".join([entry["name"].removeprefix("/dev/"), *behind])
        # Not the type the scan guessed by the name alone: it takes a SATA disk behind a SAS
        # controller for a SCSI one, whose SMART it then does not find.
        answer = ask("-i", "-H", "-A", "-l", "ssd", "-n", "standby", *behind, entry["name"], run=run)
        if "device" not in answer and not volume(answer):
            values[prom.key("disk_health_read", device=device)] = 0
        values.update(of_disk(device, answer))
    return values


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    raid = argv[1:] == ["--raid"]
    if not argv or argv[0].startswith("-") or (argv[1:] and not raid):
        print("usage: disk-metrics TEXTFILE [--raid]", file=sys.stderr)
        return CANNOT_RUN
    return run_main("disk-metrics", lambda: write_atomic(argv[0], prom.render(collect(raid=raid))))


if __name__ == "__main__":
    sys.exit(main())
