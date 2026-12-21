"""slurm_gres_devices: the device files gres.conf gives a node for one GRES.
slurm_gres_unmatched: the GPU Types of a node's lines that AutoDetect cannot match.

    {{ lookup('template', slurm_gres_conf_template) | slurm_gres_devices(inventory_hostname) }}
    {{ lookup('template', slurm_gres_conf_template) | slurm_gres_unmatched(inventory_hostname, names) }}

A hand-maintained gres.conf states facts about hardware (how many GPUs, which
/dev/nvidiaN) next to site policy (Cores, the Type names users request). The deploy
checks the facts against the node; the policy is the site's and is never compared.
Returns the sorted device files of the node's Name=<name> lines, or None when
AutoDetect (other than off) applies to the node, since Slurm then finds them itself.
The node's records and its AutoDetect are read as the node's health check reads them
(cluster_tools gres_topology.node_records), host lists (NodeName=gpu[1-3],
File=/dev/nvidia[0-3,5]) with cluster_tools, the one implementation of Slurm's host list
syntax in this repository.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools.gres_topology import node_records  # noqa: E402
from cluster_tools.slurm import hostnames  # noqa: E402


def slurm_gres_devices(text, host, name="gpu"):
    lines, autodetect = node_records(text, host)
    if autodetect != "off":
        return None
    devices = set()
    for line in lines:
        keys = {k.lower(): v for k, v in line.items()}
        if keys.get("name") == name and "file" in keys:
            devices.update(hostnames(keys["file"]))
    return sorted(devices)


def slurm_gres_unmatched(text, host, names, name="gpu"):
    """The Type of each of HOST's Name=<name> lines in gres.conf TEXT that is part of none
    of NAMES (the names the node's GPUs report to NVML, nvidia-smi --query-gpu=name), in
    order; [] where AutoDetect is off. Under AutoDetect Slurm keeps a found GPU for a
    line only when the line's Type, case aside, is part of its name lowercased with each
    space an underscore (gres_gpu.c _normalize_sys_gres_types,
    gpu_common_underscorify_tolower); otherwise it ignores the GPUs it found, and a line
    without File is dropped, so the node has fewer GPUs than slurm.conf gives it."""
    lines, autodetect = node_records(text, host)
    if autodetect == "off":
        return []
    found = [str(n).strip().lower().replace(" ", "_") for n in names if str(n).strip()]
    out = []
    for line in lines:
        keys = {k.lower(): v for k, v in line.items()}
        wanted = str(keys.get("type", "")).lower()
        if keys.get("name") == name and wanted and not any(wanted in n for n in found):
            out.append(keys["type"])
    return out


class FilterModule:
    def filters(self):
        return {"slurm_gres_devices": slurm_gres_devices, "slurm_gres_unmatched": slurm_gres_unmatched}
