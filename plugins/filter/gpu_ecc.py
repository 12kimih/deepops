"""Which GPUs differ from the ECC mode a site declares, from the role's NVML report
(roles/nvidia_ecc/files/gpu_ecc_report.py: index, current, pending, bus_width).

    {{ stdout | gpu_ecc_plan('by-memory') }} -> {"set": [{"index": 1, "mode": "enabled"}, ...],
                                                  "reboot": [indices still running another mode],
                                                  "unsupported": [indices with no ECC]}

set holds each GPU whose pending mode differs, with the mode it is to take.

The mode is enabled, disabled, or by-memory: each GPU by its memory, ECC on HBM and off
on GDDR. HBM keeps its check bits beside the data, so ECC costs it no capacity and
catches the errors row remapping then repairs; on GDDR it takes about a sixteenth of the
memory and some bandwidth. The memory is told by the bus width: an HBM stack's interface
is 1024 bits, and no GDDR board is wider than 512. A GPU whose width NVML does not give
is left as it is under by-memory, and counted unsupported.

The mode is stored on the GPU and survives reboots; a change is pending until the GPU
is reset, which on a node in service means its next reboot.
"""

MODES = ("enabled", "disabled", "by-memory")
STATES = ("enabled", "disabled")
HBM_BUS_BITS = 1024


def wanted(mode, bus_width):
    """The ECC state MODE asks of a GPU with a BUS_WIDTH-bit memory bus; None: unknown."""
    if mode != "by-memory":
        return mode
    if bus_width <= 0:
        return None
    return "enabled" if bus_width >= HBM_BUS_BITS else "disabled"


def gpu_ecc_plan(stdout, mode):
    want_mode = str(mode).lower()
    if want_mode not in MODES:
        raise ValueError(f"ECC mode must be one of {MODES}, not {mode!r}")
    plan = {"set": [], "reboot": [], "unsupported": []}
    for line in (stdout or "").splitlines():
        fields = [f.strip().lower() for f in line.split(",")]
        if len(fields) != 4 or not fields[0].isdigit():
            continue
        index, current, pending = int(fields[0]), fields[1], fields[2]
        want = wanted(want_mode, int(fields[3]) if fields[3].isdigit() else 0)
        if current not in STATES or pending not in STATES or want is None:
            plan["unsupported"].append(index)
            continue
        if pending != want:
            plan["set"].append({"index": index, "mode": want})
        if current != want:
            plan["reboot"].append(index)
    return plan


class FilterModule:
    def filters(self):
        return {"gpu_ecc_plan": gpu_ecc_plan}
