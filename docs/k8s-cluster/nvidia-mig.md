# NVIDIA MIG

Supporting Multi-Instance GPUs (MIG) in Kubernetes

- [NVIDIA MIG](#nvidia-mig)
  - [Enabling MIG](#enabling-mig)
  - [Configuring MIG Mode in Kubernetes](#configuring-mig-mode-in-kubernetes)
  - [Configuring MIG Devices](#configuring-mig-devices)
  - [Using MIG in Kubernetes](#using-mig-in-kubernetes)

Multi-Instance GPU or MIG is a feature of the NVIDIA A100 and newer data center GPUs that allows a single GPU to be partitioned into several smaller GPUs. For more information see the [NVIDIA MIG page](https://www.nvidia.com/en-us/technologies/multi-instance-gpu/).

There are two methods that can be used to administer MIG. This guide details the K8s native method that relies on the NVIDIA MIG Manager service included with the [NVIDIA GPU Operator](https://github.com/NVIDIA/gpu-operator) and installed by default if `deepops_gpu_operator_enabled` is set to `true`. The alternative method is a bare-metal solution using the mig-parted systemd service which can be installed using the [nvidia-mig.yml](../../playbooks/nvidia-software/nvidia-mig.yml) playbook and configured following the [official documentation](https://github.com/NVIDIA/mig-parted).

Supporting MIG requires several administrative steps and open source projects.

_Projects, all part of the GPU Operator:_

- [GPU Device Plugin](https://github.com/NVIDIA/k8s-device-plugin)
- [GPU Feature Discovery](https://github.com/NVIDIA/k8s-device-plugin) (now part of the device plugin repository)
- [NVIDIA K8s MIG Manager](https://github.com/NVIDIA/mig-parted/tree/master/deployments/gpu-operator)

_Admin Steps:_

- Enable MIG
- Configure MIG mode ('single' or 'mixed')
- Configure MIG (Kubernetes configmap)
- Update Application/YAML to support MIG

## Enabling MIG

The MIG Manager of the GPU Operator turns MIG mode on and off itself, as the profile a node is
labelled with needs it. It first ends every GPU pod of the node, and the change may need the
node to reboot.

## Configuring MIG Mode in Kubernetes

By default, MIG support for Kubernetes is enabled in DeepOps. The default MIG strategy used is set to `mixed`. This can be controlled by the `k8s_gpu_mig_strategy` variable in `config/group_vars/k8s_cluster.yml`. The "mixed" strategy is recommended for new deployments. For more information about strategies see the GPU Device Plugin [README](https://github.com/NVIDIA/k8s-device-plugin#deployment-via-helm).

If DeepOps is being used to manage a Kubernetes cluster that was deployed using another method, MIG can be enabled by running:

```bash
ansible-playbook playbooks/k8s-cluster/nvidia-gpu-operator.yml
```

> Note, the same command can be used to re-configure a new strategy

## Configuring MIG Devices

Each node's label `nvidia.com/mig.config` names the profile it is divided by, `all-disabled` at
first. The MIG Manager writes the profiles a node's GPUs can have into the ConfigMap
`<node>-mig-config` when it starts (`all-1g.10gb`, `all-balanced`, `all-disabled` and so on), so
look there first; with an old driver, such as branch 535, it uses `default-mig-parted-config` instead.

Do one node at a time: keep new pods off it, let its GPU pods end, set the profile, and wait for
the state to be `success`.

```bash
kubectl get configmap -n gpu-operator gpu01-mig-config -o yaml | grep -E '^ +all-'   # what gpu01 can have
kubectl cordon gpu01
kubectl label node gpu01 nvidia.com/mig.config=all-1g.10gb --overwrite
kubectl get node gpu01 -L nvidia.com/mig.config.state -w     # pending, then success
kubectl describe node gpu01 | grep nvidia.com/mig-            # with the mixed strategy
kubectl uncordon gpu01
```

For information on configuring MIG see the [official documentation](https://docs.nvidia.com/datacenter/tesla/mig-user-guide/).

## Using MIG in Kubernetes

Full details are in [GPU Operator with MIG](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-operator-mig.html).

Example YAML:

```yaml
# Request a MIG using nodeSelector
apiVersion: v1
kind: Pod
metadata:
  name: gpu-pod
spec:
  nodeSelector:
    nvidia.com/gpu.product: A100-SXM4-40GB-MIG-1g.5gb
  containers:
    - name: cuda-nbody-container
      image: nvcr.io/nvidia/k8s/cuda-sample:nbody
      resources:
        limits:
          nvidia.com/gpu: 1
```

> Single Strategy, note the nodeSelector

```yaml
# Request MIG using resource limit
apiVersion: v1
kind: Pod
metadata:
  name: gpu-pod
spec:
  containers:
    - name: cuda-nbody-container
      image: nvcr.io/nvidia/k8s/cuda-sample:nbody
      resources:
        limits:
          nvidia.com/mig-1g.5gb: 1
```

> Mixed Strategy, note the resource limit
