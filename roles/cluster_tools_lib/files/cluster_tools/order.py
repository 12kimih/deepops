"""order: the one sort key of each kind of thing the cluster's lists name. Everything
ascends: what stands first in one list stands first in every other, whatever prints it.

    host(name)         a host: the site's own list (its numbers up; servers that are each a
                       cluster of their own as pools are)
    gpu_type(name)     a GPU type, the oldest generation first
    pool(name)         a partition: CPU-only pools, then by GPU generation or by node number
    account(name)      a Slurm account, a team: as the site's accounting file lists them
    qos(name)          a QoS: by priority, the lowest first, a team's before the next one's
    job(...)           a job on nodes: its pool, its first node, then on that node by its QoS,
                       or first by its GPU there
    waiting(...)       a job that waits: its pool, then its priority, the lowest first as its QoS
                       is: the last of a pool starts next; in one list with those on nodes it
                       comes after its pool's
    site_qos(), site_pools()   what the site has of them: a list of the past shows a QoS or
                       a partition gone since as vocab.PAST
    record(job)        either, of a job as Slurm's JSON gives it

A name the site does not list comes after those it does. No program sorts one of these kinds
by a key of its own (tests/order): `sorted(names, key=order.host)`.

The data are the site's settings, worked out once at the deploy: the site facts (cluster.json:
hosts, gpu_order, pools, job_order) and the usage rules' file (qos_order, account_order). Prometheus has the same lists as deepops_*_order (roles/prometheus), for the
alerts' texts and the dashboards. Python 3.9 or newer, standard library only.
"""

import json
from functools import lru_cache

from . import site, vocab
from .site import host_key as host
from .site import natural, order_key
from .vocab import gpu_order as gpu_type  # noqa: F401  (order.gpu_type)

# How the jobs on one node stand (the site facts' job_order, slurm_job_order): by their QoS,
# or by the first of the GPUs they hold there, then by their QoS.
JOB_ORDERS = ("qos", "gpus")


@lru_cache(maxsize=None)
def _rules(path):
    """The usage rules' file as it is, {} where there is none. Not rules.load_config, which
    needs this module, and which says itself what is wrong with a file."""
    try:
        with open(path) as f:
            found = json.load(f)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _listed(key):
    from . import rules

    return _rules(rules.config_path()).get(key)


def site_qos():
    """The QoS the site has, in their order; () where it names none."""
    return tuple(_listed("qos_order") or ())


def site_pools():
    """The partitions the site has, in their order; () where the site facts name none."""
    return tuple(site.info().get("pools") or ())


def pool(name):
    return order_key(name, site.info().get("pools") or ())


def account(name):
    return order_key(name, _listed("account_order") or ())


def qos(name):
    return vocab.qos_order(name, _listed("qos_order") or ())


_qos = qos  # job() names a QoS so


def first_pool(partitions, place=pool):
    """The pool a job stands in: the first of those its PARTITIONS name."""
    return min(map(place, partitions), default=place(""))


def job(partitions, hosts, gpus=(), qos="", id="", place=pool):
    """A job on HOSTS, holding GPUS ((host, index) pairs). PLACE: the key of a partition where a
    list has its pools in an order of its own (sq --pool-order)."""
    first = min(hosts, key=host, default="")
    gpu = min((index for h, index in gpus if h == first), default=float("inf"))
    on_node = (_qos(qos), gpu)
    if site.info().get("job_order") == "gpus":
        on_node = on_node[::-1]
    return (first_pool(partitions, place), 0, host(first), on_node, natural(id))


def waiting(partitions, priority, id=0, place=pool):
    """A job that waits: by PRIORITY upwards, as those on a node by their QoS. Of one priority
    Slurm starts the lowest ID first, so that one comes last: further down is always sooner."""
    return (first_pool(partitions, place), 1, (priority, -id))


def record(j):
    from . import slurm

    parts = [p for p in (j.get("partition") or "").split(",") if p]
    if not vocab.job_holds(j.get("job_state") or []):
        return waiting(parts, slurm.num(j.get("priority")) or 0, j["job_id"])
    hosts = slurm.hostnames(j.get("nodes") or "")
    return job(parts, hosts, slurm.job_gpus(j)[0], j.get("qos") or "", j["job_id"])
