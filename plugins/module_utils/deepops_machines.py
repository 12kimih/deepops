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


def machines(groups, *names):
    """The hosts of the groups NAMES (default: all) in GROUPS (Ansible's groups), in the
    inventory's order, each once, without the node images. A group the inventory does
    not have has none."""
    images = set(groups.get(IMAGES) or ())
    out = []
    for name in names or ("all",):
        out += [h for h in groups.get(name) or () if h not in images and h not in out]
    return out
