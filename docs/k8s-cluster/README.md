# Kubernetes Deployment Guide

Instructions for deploying a GPU cluster with Kubernetes

- [Kubernetes Deployment Guide](#kubernetes-deployment-guide)
  - [Requirements](#requirements)
  - [Installation Steps](#installation-steps)
  - [Using Kubernetes](#using-kubernetes)
  - [Optional Components](#optional-components)
    - [Kubernetes Dashboard](#kubernetes-dashboard)
    - [Persistent Storage](#persistent-storage)
      - [NFS Client Provisioner](#nfs-client-provisioner)
      - [NetApp Trident](#netapp-trident)
    - [Monitoring](#monitoring)
    - [Logging](#logging)
      - [Centralized syslog](#centralized-syslog)
    - [Container Registry](#container-registry)
    - [Load Balancer and Ingress](#load-balancer-and-ingress)
    - [Kubeflow](#kubeflow)
    - [NVIDIA Network Operator](#nvidia-network-operator)
    - [Run:ai and KAI Scheduler](#runai-and-kai-scheduler)
  - [Cluster Maintenance](#cluster-maintenance)
    - [Running the Deploy Again](#running-the-deploy-again)
    - [Adding Nodes](#adding-nodes)
    - [Removing Nodes](#removing-nodes)
    - [Reset the Cluster](#reset-the-cluster)
    - [Upgrading the Cluster](#upgrading-the-cluster)

## Requirements

- Control system to run the install process
- One or more servers on which to install Kubernetes

## Installation Steps

1. Install a supported operating system on all nodes.

   Install a supported operating system on all servers via a 3rd-party solution such as [MAAS](https://maas.io/) or [Foreman](https://www.theforeman.org/), or via an existing site-standard automated installer.
   For new Ubuntu or DGX OS 7 deployments, prefer Ubuntu autoinstall/cloud-init or MAAS and then apply DeepOps after the OS is present.

2. Set up your provisioning machine.

   This will install Ansible and other software on the provisioning machine which will be used to deploy all other software to the cluster. For more information on Ansible and why we use it, consult the [Ansible Guide](../deepops/ansible.md).

   ```bash
   # Install software prerequisites and copy default configuration
   ./scripts/setup.sh
   ```

3. Create and edit the Ansible inventory.

   Ansible uses an inventory which outlines the servers in your cluster. The setup script from the previous step will copy an example inventory configuration to the `config` directory.

   Edit the inventory:

   ```bash
   # Edit inventory and add nodes to the "KUBERNETES" section
   # Note: Etcd requires an odd number of servers
   vi config/inventory

   # (optional) Modify `config/group_vars/*.yml` to set configuration parameters
   ```

   Note that by default the Kubernetes deployment deploys the [GPU Operator](https://github.com/NVIDIA/gpu-operator) (`deepops_gpu_operator_enabled: true`), an all-in-one method that deploys the [device plugin](https://github.com/NVIDIA/k8s-device-plugin), [GPU Feature Discovery](https://github.com/NVIDIA/k8s-device-plugin) (now part of the device plugin repository), [DCGM-Exporter](https://github.com/NVIDIA/dcgm-exporter) and [MIG Manager](https://github.com/NVIDIA/mig-parted). DeepOps installs the driver on the hosts and the Operator uses it (`gpu_operator_preinstalled_nvidia_software: true`, which pre-installed drivers and DGX systems need); set it to false to have the Operator run driver containers instead, which asks for one operating system release on every GPU node. The container toolkit is the Operator's either way. The Operator needs containerd (the default) or CRI-O; NVIDIA lists CRI-O for Ubuntu 24.04 and Red Hat Enterprise Linux 8 and 9 only. To deploy only the standalone device plugin with GPU Feature Discovery, without the Operator (containerd or Docker):

   ```bash
   vi config/group_vars/k8s_cluster.yml

   # set: deepops_gpu_operator_enabled: false
   ```

4. Verify the configuration

   ```bash
   ansible all -m raw -a "hostname"
   ```

5. Install Kubernetes using Ansible and Kubespray.

   ```bash
   # NOTE: If SSH requires a password, add: `-k`
   # NOTE: If sudo on remote machine requires a password, add: `-K`
   # NOTE: If SSH user is different than current user, add: `-u ubuntu`
   ansible-playbook -l k8s_cluster playbooks/k8s-cluster.yml
   ```

   More information on Kubespray can be found in the official [Getting Started Guide](https://github.com/kubernetes-sigs/kubespray/blob/master/docs/getting_started/getting-started.md)

6. Verify that the Kubernetes cluster is running.

   ```bash
   # You may need to manually run: `sudo cp ./config/artifacts/kubectl /usr/local/bin`
   kubectl get nodes
   ```

   Optionally, verify all GPU nodes plug-ins in the Kubernetes cluster with following script.

   ```bash
   export CLUSTER_VERIFY_EXPECTED_PODS=1 # Expected number of GPUs in the cluster
   ./scripts/k8s/verify_gpu.sh
   ```

## Using Kubernetes

Now that Kubernetes is installed, consult the [Kubernetes Usage Guide](kubernetes-usage.md) for examples of how to use Kubernetes or see the [example workloads](../../workloads/examples/k8s/README.md).

## Optional Components

The following components are completely optional and can be installed on an existing Kubernetes cluster.

### Kubernetes Dashboard

DeepOps does not install Kubernetes Dashboard. The pinned Kubespray release
(the `submodules/kubespray` submodule: `git -C submodules/kubespray describe --tags`) no longer ships the dashboard add-on.

If you need a dashboard, install and configure it separately using the
[upstream Kubernetes Dashboard documentation](https://kubernetes.io/docs/tasks/access-application-cluster/web-ui-dashboard/),
including its authentication and access instructions. For air-gapped deployments,
mirror the images and charts required by that installation separately; the
Kubespray download step does not cache a dashboard add-on.

### Persistent Storage

#### NFS Client Provisioner

The default DeepOps Kubernetes storage path is the `nfs-subdir-external-provisioner` chart, backed by an NFS export on the first `kube_control_plane` node. This is a convenience default for examples, smoke tests, and small internal clusters. It is not a highly available production storage design.

To use an existing NFS server, set the `k8s_nfs_server` and `k8s_nfs_export_path` variables in `config/group_vars/k8s_cluster.yml` and set the `k8s_deploy_nfs_server` to false in `config/group_vars/k8s_cluster.yml`. Additionally, the `k8s_nfs_mkdir` variable can be set to `false` if the export directory is already configured on the server.

To manually install or re-install the `nfs-client-provisioner` run:

```bash
ansible-playbook playbooks/k8s-cluster/nfs-client-provisioner.yml
```

To skip this installation, set `k8s_nfs_client_provisioner` to `false`.

#### NetApp Trident

The Trident role is optional and community-supported in DeepOps. Use it only when the site already has a supported NetApp storage system or service and a storage owner who can validate the backend, StorageClass, and snapshot policy against current NetApp documentation.

1. Set configuration parameters.

   ```bash
   vi config/group_vars/netapp-trident.yml
   ```

   By default, the example configuration installs Trident but does not create a backend, StorageClass, or VolumeSnapshotClass. Set `create_backends`, `create_StorageClasses`, or `enable_volume_snapshots` to `true` only after replacing the example backend values with site-specific storage details and auth values. Volume snapshots also need Kubespray's snapshot CRDs and controller: set `csi_snapshot_controller_enabled: true` in `config/group_vars/k8s_cluster.yml` before deploying Kubernetes.

2. Deploy Trident using Ansible.

   ```bash
   # NOTE: If SSH requires a password, add: `-k`
   # NOTE: If sudo on remote machine requires a password, add: `-K`
   # NOTE: If SSH user is different than current user, add: `-u ubuntu`
   ansible-playbook -l k8s_cluster playbooks/k8s-cluster/netapp-trident.yml
   ```

   The playbook installs the NFS client tools on the nodes. NetApp asks to reboot a node after they are first installed, "to prevent failure when attaching volumes to containers": do that before the first volume, one node at a time.

3. Verify that Trident is running.

   ```bash
   ./tridentctl -n deepops-trident version   # trident_namespace
   ```

   Output of the above command should resemble the following:

   ```console
   +----------------+----------------+
   | SERVER VERSION | CLIENT VERSION |
   +----------------+----------------+
   | <version>      | <version>      |
   +----------------+----------------+
   ```

For more information on Trident, refer to the [official documentation](https://docs.netapp.com/us-en/trident/index.html).

### Monitoring

Deploy Prometheus and Grafana to monitor Kubernetes and cluster nodes:

```bash
./scripts/k8s/deploy_monitoring.sh
```

Available Flags:

```bash
-h      This message.
-p      Print monitoring URLs.
-d      Delete monitoring namespace and crds. Note, this may delete PVs storing prometheus metrics.
-x      Disable persistent data, this deploys Prometheus with no PV backing resulting in a loss of data across reboots.
-w      Wait and poll the grafana/prometheus/alertmanager URLs until they properly return.
```

The services can be reached from the following addresses:

- Grafana: http://\<kube_control_plane\>:30200
- Prometheus: http://\<kube_control_plane\>:30500
- Alertmanager: http://\<kube_control_plane\>:30400

We deploy our monitoring services using the [prometheus-operator](https://github.com/prometheus-operator/prometheus-operator) project.
For documentation on configuring and managing the monitoring services, please see the [prometheus-operator user guides](https://github.com/prometheus-operator/prometheus-operator/tree/master/Documentation/user-guides).
The source for our built-in Grafana dashboards can be found in [src/dashboards](../../src/dashboards).

### Logging

#### Centralized syslog

The cluster nodes forward their syslog to the first Kubernetes controller by default; set these to false in your DeepOps configuration to turn it off:

```yaml
kube_enable_rsyslog_server: false
kube_enable_rsyslog_client: false
```

For more information about our syslog forwarding functionality, please see the [centralized syslog guide](../misc/syslog.md).

### Container Registry

The default container registry hostname is `registry.local`. To set another hostname (for example, one that is resolvable outside the cluster), set `container_registry_hostname: registry.example.com` in `config/group_vars/k8s_cluster.yml`.

It asks nobody to log in, so whoever reaches port 31500 of a node can push and overwrite the images others run. The playbook refuses to install it until the site accepts that for its network, in `config/group_vars/k8s_cluster.yml`:

```yaml
container_registry_allow_unauthenticated_push: true
```

```bash
ansible-playbook --tags container-registry playbooks/k8s-cluster/container-registry.yml
python3 scripts/validation/validate_k8s.py --registry <a node>:31500   # push, pull, run by a node, delete
```

Its images are on a volume of the NFS provisioner's, and containerd on every node pulls and pushes them as `registry.local:31500/<image>` over plain HTTP (`containerd_registries_mirrors`).

### Load Balancer and Ingress

Many K8s applications require the deployment of a Load Balancer and Ingress. To deploy one, or both, of these services, refer to the [Load Balancer and Ingress Guide](ingress.md).

### Kubeflow

Kubeflow is a popular way for multiple users to run ML workloads. It exposes a Jupyter Notebook interface where users can request access to GPUs via the browser GUI and allows a user to build automated AI pipelines. To deploy Kubeflow refer to the [DeepOps Kubeflow Guide](kubeflow.md).

For more information on Kubeflow, please refer to the [official documentation](https://www.kubeflow.org/docs/about/kubeflow/).

### NVIDIA Network Operator

NVIDIA Network Operator leverages Kubernetes CRDs and Operator SDK to manage networking related components in a Kubernetes cluster. High performance networking in Kubernetes requires many components, such as Multus CNI, device drivers and plugins to be installed correctly, NVIDIA network operator aims to manage all those necessary components automatically under one operator framework to simplify the deployment, operation and management of NVIDIA networking for Kubernetes. To deploy NVIDIA network operator, please refer to the [NVIDIA Network Operator Deployment Guide in DeepOps](nvidia-network-operator.md), for more information on NVIDIA network operator, please refer to its [github](https://github.com/Mellanox/network-operator) page and this [solution guide](https://docs.nvidia.com/networking/display/COKAN10/Network+Operator).

### Run:ai and KAI Scheduler

Optional GPU-aware scheduling (queues, gang scheduling, fractional GPUs) on top of the GPU Operator, off by default. See the [Run:ai and KAI Scheduler guide](runai.md).

## Cluster Maintenance

DeepOps uses [Kubespray](https://github.com/kubernetes-sigs/kubespray) to deploy Kubernetes and therefore common cluster actions (such as adding nodes, removing them, draining and upgrading the cluster) should be performed with it. Kubespray is included as a submodule in the submodules/kubespray directory.

### Running the Deploy Again

A second run of `playbooks/k8s-cluster.yml` changes nothing of substance, but does not report
`changed=0`. Kubespray says "changed" of what it writes or asks anew each time: its CoreDNS
manifests, certificates it checks or uploads, kubeconfigs, image and archive downloads, swap.
One change is between the two of them: Kubespray sets `net.core.netdev_max_backlog` and deepops'
NFS settings (`roles/nfs_common`) raise it again. Read the run's `failed=0` and
`scripts/validation/validate_k8s.py`, not its count of changes.

### Adding Nodes

Add the new hosts to `config/inventory` under `[all]`, and under `[kube_node]`, or `[kube_control_plane]` and `[etcd]` (an odd number of hosts there). A new control-plane host goes last in its group: Kubespray cannot add one in the first place. Then run the deploy again:

```bash
# NOTE: If SSH requires a password, add: `-k`
# NOTE: If sudo on remote machine requires a password, add: `-K`
# NOTE: If SSH user is different than current user, add: `-u ubuntu`
ansible-playbook -l k8s_cluster playbooks/k8s-cluster.yml
```

It runs Kubespray's `cluster.yml`, which adds nodes of every kind, and prepares the new hosts before and after it: the kernel modules Rocky Linux 10's image leaves out, the NVIDIA driver, the host settings. Kubespray's own `scale.yml` does none of that and adds workers only. After a new control-plane host, restart the `nginx-proxy` pod on every node, as [Kubespray's page on nodes](https://github.com/kubernetes-sigs/kubespray/blob/v2.32.0/docs/operations/nodes.md) says.

Kubespray's playbooks for the other operations are run directly, from its environment (`source .venv-kubespray/bin/activate`). They read the settings of `config/group_vars` alone, so whatever Kubespray is to know stands there.

### Removing Nodes

Removing nodes can be performed with Kubespray's `remove-node.yml` playbook and supplying the node names as extra vars...

```bash
# NOTE: If SSH requires a password, add: `-k`
# NOTE: If sudo on remote machine requires a password, add: `-K`
# NOTE: If SSH user is different than current user, add: `-u ubuntu`
ansible-playbook submodules/kubespray/remove-node.yml --extra-vars "node=nodename0,nodename1"
```

This will drain `nodename0` & `nodename1`, stop Kubernetes services, delete certificates, and finally execute the kubectl command to delete the nodes.

More information on this topic may be found in the [Kubespray docs](https://github.com/kubernetes-sigs/kubespray/blob/master/docs/getting_started/getting-started.md#remove-nodes).

### Reset the Cluster

DeepOps is largely idempotent, but in some cases, it is helpful to completely reset a cluster. KubeSpray provides a best-effort attempt at this through a playbook. The script below is recommended to be run twice as some components may not completely uninstall due to time-outs/failed dependent conditions.

```bash
ansible-playbook submodules/kubespray/reset.yml
```

### Upgrading the Cluster

Refer to the [Kubespray Upgrade docs](https://github.com/kubernetes-sigs/kubespray/blob/master/docs/operations/upgrades.md) for instructions on how to upgrade the cluster.
