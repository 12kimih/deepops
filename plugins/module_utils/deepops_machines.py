"""The machines of inventory groups: their hosts without the node images the image play
adds to them.

The Warewulf image play (playbooks/provisioning/warewulf-image.yml) adds each node image
it builds as a host of its nodes' groups and of IMAGES (roles/warewulf image_open), so
the component map and each role decide there what a node gets. A membership test
(inventory_hostname in groups[...]) is then right for the image: it is to get what a
node gets. A list of hosts made from a group is not: slurm.conf would name the image as
a node, /etc/hosts give it an address, Prometheus scrape it. Every such list goes
through machines (the machines filter, plugins/filter/machines.py; tests/machines holds
the rule).
"""

# The group the image play adds each node image to (roles/warewulf image_open).
IMAGES = "warewulf-image"
# The group listing, in order, the hosts that take the cluster's one-host services (the
# accounting database's daemon, the Slack bot, the merged status messages): the first is
# the primary, each next one takes over when those before it are gone. A host it does
# not list comes after those it does, in the inventory's order; without the group, the
# inventory's order is the order.
FAILOVER = "failover"


def machines(groups, *names):
    """The hosts of the groups NAMES (default: all) in GROUPS (Ansible's groups), in the
    inventory's order, each once, without the node images. A group the inventory does
    not have has none."""
    images = set(groups.get(IMAGES) or ())
    out = []
    for name in names or ("all",):
        out += [h for h in groups.get(name) or () if h not in images and h not in out]
    return out


def failover_order(hosts, groups):
    """HOSTS in the order they take the cluster's one-host services: the FAILOVER
    group's in its order, then the others in theirs."""
    order = list(groups.get(FAILOVER) or ())
    return sorted(hosts, key=lambda h: order.index(h) if h in order else len(order))


def primary(groups, *names):
    """The host of the groups NAMES that holds a one-host service: their first machine in
    failover order, or '' when they have none."""
    return next(iter(failover_order(machines(groups, *names), groups)), "")


def monitoring_host(host, hosts, scope):
    """The host whose monitoring stack (Prometheus) watches HOST: HOST itself where SCOPE
    is host (each server its own) and it is one of HOSTS, those the prometheus component
    is on in order; else the first of HOSTS (one stack for the cluster); '' without one."""
    if scope == "host" and host in hosts:
        return host
    return next(iter(hosts), "")


def failover_hosts(groups, *names):
    """The machines of the groups NAMES that take over one another's one-host service,
    in failover order: those the FAILOVER group lists, or without any, the primary alone."""
    listed = set(groups.get(FAILOVER) or ())
    hosts = [h for h in failover_order(machines(groups, *names), groups) if h in listed]
    return hosts or [h for h in [primary(groups, *names)] if h]
