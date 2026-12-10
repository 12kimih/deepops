# Several clusters from one deepops

deepops holds no cluster's facts. Each cluster is a configuration and a docs site of its
own; the same deepops deploys every one of them.

| Repository | Holds | Visibility |
|------------|-------|------------|
| deepops | the code: roles, playbooks, tools, the docs site toolkit | public |
| `<cluster>-cluster-config` | the inventory, group_vars, host_vars, people, schedule, vaulted secrets, the sensitive-pattern list | private |
| `<cluster>-cluster-docs` | the user docs' pages and `data/site.json` ([docs-site.md](docs-site.md)) | public |

## One checkout per cluster

A cluster is deployed from a deepops checkout whose `config/` is that cluster's config
repository ([managing-cluster-config.md](managing-cluster-config.md)). An operator of two
clusters keeps two checkouts; a tool run outside a checkout reads `DEEPOPS_CONFIG_DIR`.
Everything that differs between clusters is a setting; a difference no setting expresses
is a change to deepops that adds one, with its default keeping every other cluster as it is.

## What a cluster on OpenHPC needs of deepops

The roles were written for Ubuntu hosts that deepops installs Slurm on. A cluster
provisioned by OpenHPC with Warewulf (EL9 hosts, stateless compute images, Slurm from the
OpenHPC packages, configless `slurmd`) needs, in this order:

1. **Preflight on EL9.** `scripts/validation/deepops_doctor.py` and
   `scripts/setup.sh` on an EL9 provisioning host (dnf, the system Python left alone: uv
   provides the one deepops runs).
2. **Slurm installed by someone else.** A switch under which `roles/slurm` renders and
   manages the configuration files (slurm.conf, the job_submit policy, cgroup.conf,
   accounting) and never installs, builds or removes a Slurm package; the role's
   `os_family == 'Debian'` assertion becomes a per-task requirement of the install path.
3. **A node image as the target.** On stateless nodes a change to a compute host lasts
   until its next boot. The compute-side roles run against the image (Warewulf's
   container, `wwctl container exec`/`shell`), then the image is rebuilt and the nodes
   rebooted in a maintenance window; the head and login nodes stay ordinary hosts.
4. **EL9 package paths, role by role,** for the roles the cluster runs, each verified
   with its validator on the cluster.
5. **Email as a way to tell people** (`cluster_notify_medium: email`). Every notice to a
   person is a Slack DM today; `roles/slurm_usage_report` refuses `email` until a role
   sends it, so a cluster without Slack deploys no rule that only tells.

Until each lands, a cluster's config states the intent and its docs say what runs; the
validators, not the playbook's exit, say whether a component works.
