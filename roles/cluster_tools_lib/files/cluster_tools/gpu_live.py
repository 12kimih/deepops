"""gpu_live: what each GPU is doing now, from the monitoring stack, keyed by Slurm's index.

    read(api)  -> {(host, index): {"busy", "memory", "capacity", "power", "temperature",
                                   "slowdown", "outside"}}

Slurm says which job holds a GPU; only the GPU says whether it works, and only the host
sees a process that runs on it outside any job. Both reach Prometheus already, keyed
the way Slurm numbers the GPUs (rules/slurm.yml, device="nvidia<IDX>"):

  busy      the graphics engine's active share, NVML's utilisation where the GPU has no
            profiling (host_device:dcgm_busy_ratio:max), 0 to 1
  memory    the memory in use, bytes (host_device:dcgm_fb_used_bytes:max)
  capacity  the card's memory, bytes (DCGM_FI_DEV_FB_CAPACITY_BYTES, keyed as the others)
  power     the board's draw, watts (host_device:dcgm_power_watts:max)
  temperature  the GPU's, degrees Celsius (DCGM_FI_DEV_GPU_TEMP_CELSIUS, keyed as the others)
  slowdown  the temperature at which its clocks slow down, degrees Celsius
            (DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS)
  outside   the processes on the GPU in no Slurm job, [{user, process, bytes}], largest
            first (host_evidence_gpu_process_bytes, cluster_tools.host_evidence)

A figure Prometheus has no series for is None; a GPU it has none for at all is absent.
DCGM is sampled every scrape, host_evidence every minute: the figures are that old at
most. Python 3.9 or newer, standard library only.
"""

import re

from .prometheus import Error, Prometheus

# Short: a view that redraws every few seconds waits no longer than this for its figures.
TIMEOUT = 5


def _by_device(metric):
    """METRIC, a DCGM field per GPU, keyed by Slurm's index as the recorded series are."""
    return (
        f"max by (host, gpu) ({metric}) * on (host, gpu) group_left (device) host_gpu:dcgm_slurm_device:info"
    )


SERIES = {
    "busy": "host_device:dcgm_busy_ratio:max",
    "memory": "host_device:dcgm_fb_used_bytes:max",
    "capacity": _by_device("DCGM_FI_DEV_FB_CAPACITY_BYTES"),
    "power": "host_device:dcgm_power_watts:max",
    "temperature": _by_device("DCGM_FI_DEV_GPU_TEMP_CELSIUS"),
    "slowdown": _by_device("DCGM_FI_DEV_GPU_TEMP_SLOWDOWN_CELSIUS"),
}
OUTSIDE = "host_evidence_gpu_process_bytes"
FIGURES = tuple(SERIES)
_DEVICE = re.compile(r"nvidia(\d+)")

__all__ = ["Error", "FIGURES", "read", "api_for"]


def _key(metric):
    found = _DEVICE.fullmatch(str(metric.get("device", "")))
    host = metric.get("host")
    return (str(host), int(found.group(1))) if host and found else None


def _value(sample):
    try:
        return float(sample["value"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def merge(results):
    """{(host, index): figures} from RESULTS, {name: the result list of an instant query}
    for each of SERIES and OUTSIDE (the reading read() makes, apart for tests)."""
    gpus = {}

    def gpu(key):
        return gpus.setdefault(key, {**dict.fromkeys(FIGURES), "outside": []})

    for name in SERIES:
        for sample in results.get(name) or []:
            key, value = _key(sample.get("metric") or {}), _value(sample)
            if key is not None and value is not None:
                gpu(key)[name] = value
    for sample in results.get("outside") or []:
        metric = sample.get("metric") or {}
        key, value = _key(metric), _value(sample)
        if key is not None and value is not None:
            gpu(key)["outside"].append(
                {"user": metric.get("user", ""), "process": metric.get("process", ""), "bytes": value}
            )
    for g in gpus.values():
        g["outside"].sort(key=lambda p: (-p["bytes"], p["user"], p["process"]))
    return gpus


def read(api, hosts=None):
    """What each GPU is doing now (merge), from API (a Prometheus); only HOSTS' when given
    (matched here: a host name in a PromQL regex would need its own escaping). Error when
    Prometheus gives no usable answer."""
    results = {name: api.query(series) for name, series in SERIES.items()}
    results["outside"] = api.query(OUTSIDE)
    gpus = merge(results)
    return gpus if hosts is None else {k: v for k, v in gpus.items() if k[0] in set(hosts)}


def api_for(url):
    """A Prometheus client for the live figures (TIMEOUT), or None without a URL."""
    return Prometheus(url, timeout=TIMEOUT) if url else None
