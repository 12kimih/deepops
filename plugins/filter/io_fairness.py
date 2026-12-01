"""roles/io_fairness: the devices cluster_tools.io_fairness is given, from the site's models."""

import math

from ansible.errors import AnsibleFilterError


def io_fairness_devices(models, enable):
    """[{mount, enable, model, qos}] from MODELS ({mount: {model, qos, ...}}, as
    scripts/deepops/io_model.py prints each), sorted by mount; the record of the run
    (measured, command, latency) stays in the config. An entry without its model or
    targets is refused here, before a host is touched."""
    out = []
    for mount, entry in sorted(dict(models).items()):
        missing = [k for k in ("model", "qos") if not isinstance((entry or {}).get(k), dict)]
        if missing:
            raise AnsibleFilterError(
                f"io_fairness_devices: {mount} has no {' or '.join(missing)} (io_model.py prints both)"
            )
        out.append(
            {"mount": mount, "enable": bool(enable), "model": dict(entry["model"]), "qos": dict(entry["qos"])}
        )
    return out


# blk-iocost's page: the unit of a transfer's cost in its linear model.
IOC_PAGE_SIZE = 4096


def _lcoefs(bps, seqiops, randiops):
    """Seconds a byte, a sequential I/O and a random I/O cost, as blk-iocost's calc_lcoefs
    derives them from the model (an I/O costs its seek part plus its pages; the seek part
    is what an I/O of one page costs past its page), in seconds instead of vtime."""
    page = 1 / math.ceil(bps / IOC_PAGE_SIZE) if bps else 0.0
    return {"byte": page / IOC_PAGE_SIZE,
            "seqio": max(1 / seqiops - page, 0.0) if seqiops else 0.0,
            "randio": max(1 / randiops - page, 0.0) if randiops else 0.0}  # fmt: skip


def io_cost_coefficients(models):
    """{mount: {"read": {byte, seqio, randio}, "write": {...}}}: the seconds of the disk
    behind each measured mount a byte and an I/O cost, from its model (io.cost.model), the
    one measure of disk time the rules and the notices estimate everyone's load with
    (roles/prometheus rules io-usage.yml)."""
    out = {}
    for dev in io_fairness_devices(models, False):
        m = dev["model"]
        out[dev["mount"]] = {"read": _lcoefs(m["rbps"], m["rseqiops"], m["rrandiops"]),
                             "write": _lcoefs(m["wbps"], m["wseqiops"], m["wrandiops"])}  # fmt: skip
    return out


class FilterModule:
    def filters(self):
        return {"io_fairness_devices": io_fairness_devices, "io_cost_coefficients": io_cost_coefficients}
