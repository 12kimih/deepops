# RoCE in Kubernetes pods

Pods that train on several nodes reach each other's GPUs over RDMA. On Ethernet that is RoCE
(RDMA over Converged Ethernet), and SR-IOV gives each pod a virtual function of the adapter,
past the host's network stack. This page has what to decide, how to check the network under
Kubernetes, and what a test of 2020 measured. The deployment itself is the
[Network Operator's guide](nvidia-network-operator.md), with
`nvidia_network_operator_link_type: eth`.

- [Design](#design)
- [Check the switch](#check-the-switch)
- [Check the adapters](#check-the-adapters)
- [Run a job](#run-a-job)
- [What a test measured, 2020 and 2021](#what-a-test-measured-2020-and-2021)

## Design

- Every switch on the path handles RoCE traffic as a class of its own. ECN marks congestion;
  with PFC the network is lossless besides. RoCE traffic and its congestion notifications need
  the same priorities on the hosts and on every switch.
- RoCEv2, over UDP port 4791, crosses routers; RoCEv1 stays within one Ethernet segment. An
  adapter offers both, one entry of its GID table each.
- Give each adapter a subnet of its own, and spread the adapters of a node over the switches
  (rails), those on one PCIe switch or NUMA node first. The test below did the former, and
  used no bond.
- A pod gets one virtual function per network it names.

## Check the switch

On an NVIDIA Spectrum switch with Cumulus Linux, `nv set qos roce` sets the lossless mode (PFC
and ECN) and `nv set qos roce mode lossy` ECN alone; `nv show qos roce` shows what is in force
([RDMA over Converged Ethernet](https://docs.nvidia.com/networking-ethernet-software/cumulus-linux/Layer-1-and-Switch-Ports/Quality-of-Service/RDMA-over-Converged-Ethernet-RoCE/)).
Both put RoCE in switch priority 3 and its notifications in 6. Another maker's switch has its
own commands for the same.

## Check the adapters

Before Kubernetes, on the hosts. The GID table says which index is RoCEv2
([RDMA over Converged Ethernet](https://docs.nvidia.com/doca/sdk/rdma+over+converged+ethernet/index.html));
the number differs between hosts and changes with their addresses, so read it, do not copy it:

```bash
cd /sys/class/infiniband/mlx5_0/ports/1
grep . gid_attrs/types/* gids/* 2>/dev/null | grep -v '0000:0000:0000:0000:0000:0000:0000:0000'
```

Then measure between two nodes with
[perftest](https://github.com/linux-rdma/perftest), the server first:

```bash
ib_write_bw -d mlx5_0 -x <index> --report_gbits                      # on gpu01
ib_write_bw -d mlx5_0 -x <index> --report_gbits <gpu01's address>    # on gpu02
```

`BW average` should come near the port's rate. RoCE does not show in the interface's Ethernet
counters; the port's own are in `/sys/class/infiniband/mlx5_0/ports/1/counters/`.

## Run a job

[`multi_node_roce_jobfile.yml`](../../workloads/examples/k8s/roce/multi_node_roce_jobfile.yml)
runs `all_reduce_perf` of [nccl-tests](https://github.com/NVIDIA/nccl-tests) on two nodes. Set
the image, the networks and their resources in it; its comments say what each must be. NCCL
finds the RoCEv2 index by itself (`NCCL_IB_GID_INDEX`), and with `NCCL_DEBUG=INFO` its log
names the transport it took: `NET/IB` is RDMA, `NET/Socket` is not.

```bash
kubectl create -f workloads/examples/k8s/roce/multi_node_roce_jobfile.yml
kubectl logs -n default -f -l training.kubeflow.org/job-name=nccl-roce,training.kubeflow.org/job-role=launcher
kubectl delete -f workloads/examples/k8s/roce/multi_node_roce_jobfile.yml
```

## What a test measured, 2020 and 2021

These figures are history: they show what SR-IOV cost then, not what to expect of today's
hardware or of the versions DeepOps installs now.

| | March 2020 | Early 2021 |
|---|---|---|
| Nodes | 2 DGX-1 (8 V100 each), 2 ConnectX-5 100 Gb/s ports used per node | the same |
| Switch | Spectrum SN2700, Onyx 3.8, ECN without PFC | the same |
| Kubernetes | 1.15 and 1.16 | 1.18.9 |
| CUDA, NCCL | 10.1, 2.5.6 | 11.2.1, 2.8.4 |
| Open MPI | 3.1.5 and 4.0.0 | 4.1.0 |
| Host driver | MOFED 4.7 and 4.6 | MOFED 5.2 |
| TensorFlow, Horovod | 2.1.0, not recorded | 2.4.1, 0.21.3 |

- Between the hosts `ib_write_bw` averaged 92.40 Gb/s on a 100 Gb/s port.
- `all_reduce_perf` over 16 GPUs in pods reached a bus bandwidth of 22.9 GB/s at 2 GiB.
- Pods with SR-IOV were as fast as the bare hosts, and well ahead of pods over IP sockets:

  <img src="https://github.com/NVIDIA/deepops/raw/master/docs/img/nccl_latency_ring.PNG" alt="NCCL latency: bare metal, SR-IOV pods and pods over sockets" width="80%">

  <img src="https://github.com/NVIDIA/deepops/raw/master/docs/img/nccl_bandwidth_ring.PNG" alt="NCCL bandwidth: bare metal, SR-IOV pods and pods over sockets" width="80%">

- ResNet-50 in TensorFlow with Horovod gained 7 to 8% from RoCE (2021), with synthetic data as
  with real images:

  <img src="https://github.com/NVIDIA/deepops/raw/master/docs/img/roce_resnet50.PNG" alt="ResNet-50 throughput with and without RoCE" width="80%">
