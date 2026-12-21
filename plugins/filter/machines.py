"""machines: the hosts of inventory groups that are machines, not node images.

    {{ groups | machines('slurm-node') }}           -> [host, ...] in inventory order
    {{ groups | machines('slurm-master', 'slurm-nfs') }}   the hosts of either, each once
    {{ groups | machines }}                         -> every machine (group all)
    {{ groups | primary('slurm-master') }}          -> the one that holds a one-host
                                                       service, or '' (failover order)
    {{ hosts | failover_order(groups) }}            -> HOSTS in the order they take over
    {{ groups | failover_hosts('slurm-master') }}   -> those of the failover group in its
                                                       order, or the primary alone
    {{ host | monitoring_host(hosts, scope) }}      -> the host whose Prometheus watches
                                                       HOST (roles/prometheus_paths)

What every list of hosts made from a group goes through: the image play adds a node
image to its nodes' groups (plugins/module_utils/deepops_machines.py). A membership test stays
inventory_hostname in groups[...].
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from deepops_machines import IMAGES, failover_hosts, failover_order, machines, monitoring_host, primary  # noqa: E402, F401  (IMAGES: scripts/docs/site_facts.py)


class FilterModule:
    def filters(self):
        return {
            "machines": machines,
            "primary": primary,
            "failover_order": failover_order,
            "failover_hosts": failover_hosts,
            "monitoring_host": monitoring_host,
        }
