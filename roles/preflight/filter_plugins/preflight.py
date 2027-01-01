"""What a deploy's first play says would stop it later (roles/preflight), one sentence each.

look | preflight_refusals(unset=..., account=..., ...)   -> [sentence, ...] for one host
{host: [sentence, ...]} | preflight_said                 -> each sentence once, its hosts first
role | platform_refusal_of(deepops_platforms, facts)     -> why the role may not run there
"""

import importlib.util
from pathlib import Path


def _platforms():
    path = Path(__file__).resolve().parents[3] / "plugins" / "filter" / "platforms.py"
    spec = importlib.util.spec_from_file_location("preflight_platforms", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def refusals(
    look,
    unset,
    account,
    people,
    services,
    ssh_users,
    outside_users,
    shared_dirs_users,
    reserve,
    ports,
    masked,
    networks_for=(),
    macs=(),
):  # one argument a question
    """LOOK is the module host_look's; SSH_USERS, OUTSIDE_USERS and SHARED_DIRS_USERS are None
    where the host has no such list; PORTS {component: [port, ...]} are those it gets for the
    first time; NETWORKS_FOR the components that need cluster_networks where it is empty, and
    MACS what plugins/filter/networks.py finds wrong with the declared cluster_mac."""
    out = [
        f"{name} is not set in config/group_vars, or still the placeholder "
        f"(encrypted: uv run scripts/deepops/vault_set.py {name})"
        for name in unset
    ]
    uid = look["account_uid"]
    if ssh_users is not None and account != "root" and account not in ssh_users:
        out.append(
            f"Ansible connects as {account}, which is not in slurm_allow_ssh_user: the host would "
            "refuse its next login (for a roster, give the person the admin role)"
        )
    if outside_users is not None and not outside_users:
        out.append(
            "node_user_policy_jobs_only_users is empty: nobody could work on the host outside a job "
            "(give the administrators the admin role in people.yml)"
        )
    elif outside_users is not None and account not in outside_users:
        if uid is not None and int(people[0]) <= uid <= int(people[1]):
            out.append(
                f"Ansible connects as {account}, which is not in node_user_policy_jobs_only_users: the "
                "host would end the deploy's own connection as a process outside every job"
            )
    services = {int(s) for s in services}
    # root's logins and the services' keep the host's own (login_private_dirs_excluded)
    keeps = account == "root" or uid in services
    if shared_dirs_users is not None and account not in shared_dirs_users and not keeps:
        out.append(
            f"Ansible connects as {account}, which is not in login_private_dirs_admins: its next login "
            "would have a /tmp and mounts of its own, and a run from there would not act on the host "
            "(for a roster, give the person the admin role)"
        )
    if reserve and look["reserve_too_much"]:
        out.append(
            f"cluster_tools_system_reserve keeps {look['kept_cpus']} CPUs and {look['reserve_memory']} "
            f"bytes of memory for the system, more than half of the host's {look['cpus']} CPUs or "
            f"{look['memory']} bytes: set it for this host"
        )
    if networks_for:
        out.append(
            f"cluster_networks is empty, and {' and '.join(networks_for)} would take the cluster's own "
            "traffic for a stranger's: list the cluster's networks as CIDRs"
        )
    if macs:
        out.append(
            "ingress_policy_mac_binding needs every host's cluster_mac, or false to bind none: "
            + "; ".join(macs)
        )
    for component, wanted in sorted(ports.items()):
        for port in sorted({int(p) for p in wanted} - {0}):
            for holder in look["ports"].get(str(port), []):
                person = holder["uid"] is not None and int(people[0]) <= holder["uid"] <= int(people[1])
                if (person and holder["uid"] not in services) or holder["container"]:
                    continue  # the service stops a person's as it starts; a container may be its own
                if holder["unit"] in masked:
                    continue
                out.append(
                    f"port {port}, which {component} serves, is held by {holder['label']}: stop it, or "
                    "give the component another port"
                )
    return out


def said(by_host):
    """Each sentence once, after the hosts it is true of, in the hosts' order."""
    hosts = {}
    for host, sentences in by_host.items():
        for sentence in sentences:
            hosts.setdefault(sentence, []).append(host)
    return [f"{', '.join(names)}: {sentence}" for sentence, names in hosts.items()]


def platform_refusal_of(role, platforms, facts):
    return _platforms().platform_refusal(platforms, facts, role)


class FilterModule:
    def filters(self):
        return {
            "preflight_refusals": refusals,
            "preflight_said": said,
            "platform_refusal_of": platform_refusal_of,
        }
