# Run:ai and KAI Scheduler (optional)

DeepOps can install open-source GPU scheduling on top of the GPU Operator. It is
**off by default** and changes nothing until you choose a mode.

| `runai_mode` | What you get | Status in 26.11 |
|---|---|---|
| `off` (default) | Nothing installed. | |
| `kai` | [KAI Scheduler](https://github.com/kai-scheduler/KAI-Scheduler): fair-share queues, gang scheduling, bin-packing, and pods that ask for a fraction of a GPU. | Supported. |
| `platform` | The Run:ai control plane and cluster: the above plus projects and quotas, a web UI, CLI and REST API. | **Experimental.** Included only if it passes a live check before the release freeze. |

The modes exclude each other. The Run:ai cluster chart ships its own KAI
Scheduler, so the role refuses to install one beside the other. Switch by
removing the first (`-e runai_state=absent`), then installing the second.

Not covered: multi-cluster setups, Knative/KServe/Training Operator add-ons,
and any DeepOps-owned UI. The web UI in `platform` mode is the upstream one.

## Requirements

- A DeepOps Kubernetes cluster with the GPU Operator (or the device plugin) and
  at least one node that advertises `nvidia.com/gpu`. The role refuses to run
  without one.
- Kubernetes 1.35 to 1.37 (the Kubespray default in this release is inside that range).
- `kai`: nothing else.
- `platform`, which you must provide before running the role:
  - versions of the GPU Operator, the Network Operator and Kubernetes that Run:ai is
    supported with ([support matrix](https://docs.nvidia.com/run-ai/self-hosted/v3.0/documentation/installation-and-configuration/support-matrix);
    `runai_platform_gpu_operator_versions` and its neighbours in `roles/runai/defaults/main.yml`).
    The DeepOps defaults of both operators are newer, and the role refuses to install beside
    them, naming the version it found, those it takes and the setting. For such a cluster set
    `gpu_operator_chart_version` (and `nvidia_network_operator_version`, where that operator
    is used) to one within them and deploy it first
  - a default StorageClass (`playbooks/k8s-cluster/nfs-client-provisioner.yml`)
  - a load balancer for a `LoadBalancer` service ([Load Balancer and Ingress](ingress.md)),
    or set `runai_platform_ingress_service_type: NodePort` (26.11 live-tested
    NodePort, and `LoadBalancer` with MetalLB on a single node for both the
    ingress and the Gateway API paths; reaching that address from another
    machine was not part of the test)
  - `kube-prometheus-stack` at `runai_platform_prometheus_min_version` or newer (`scripts/k8s/deploy_monitoring.sh`
    installs a newer one by default)
  - a DNS name for the control plane, and a TLS certificate for it
  - room: the control plane alone wants about 10 CPU cores, 12 GB of memory and
    110 GB of disk; the cluster services about 10 cores, 20 GB, 50 GB. See the
    [Run:ai system requirements](https://docs.nvidia.com/run-ai/self-hosted/v3.0/documentation/installation-and-configuration/system-requirements.md)
    for production sizing; DeepOps only tests a single large node.

## Pinned versions

The charts and images are pinned in `roles/runai/defaults/main.yml` and listed in
[the generated version table](../deepops/versions.md). The KAI Scheduler chart stays
on the v0.18 long-term-support line, and the gpu-fractioning component ships inside it.

## Install KAI Scheduler

1. Set the mode in `config/group_vars/k8s_cluster.yml`:

   ```yaml
   runai_mode: kai
   ```

2. Preview, then apply (runs on the first control-plane node):

   ```bash
   ansible-playbook -l kube_control_plane playbooks/k8s-cluster/runai.yml --check --diff
   ansible-playbook -l kube_control_plane playbooks/k8s-cluster/runai.yml
   ```

3. Check it:

   ```bash
   python3 scripts/validation/validate_runai.py --json
   ```

   The validator creates a temporary namespace and proves, with real pods, that
   (a) a pod using `schedulerName: kai-scheduler` in a queue ran `nvidia-smi`
   and completed, and (b) two pods that each asked for half a GPU landed on the
   same GPU and both completed. It requires `"ok": true`; if it is false, each
   entry in `failures` names the problem. The temporary namespace is deleted on
   success and kept on failure so you can look at it. The validator only ever
   creates a new namespace (labelled `deepops.nvidia.com/runai-validate=owned`) and
   deletes only what it created: if `--namespace` already exists it refuses and
   touches nothing.

Rerunning the playbook is safe; a converged run reports `changed=0`.

### Submit a pod

Pods need three things: the scheduler name, a queue label, and (for a fraction) an
annotation. A fresh install creates `default-queue`.

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: half-gpu
  labels:
    kai.scheduler/queue: default-queue
  annotations:
    gpu-fraction: "0.5"
spec:
  schedulerName: kai-scheduler
  containers:
    - name: main
      image: nvcr.io/nvidia/cuda:<tag>  # ngc_ready_cuda_container in docs/deepops/versions.md
      command: ["nvidia-smi", "-L"]
```

Use a namespace of your own, not `kai-scheduler`. A pod cannot ask for both a
fraction and a whole GPU. Without `gpu-memory.*` settings (below), a fraction is
a scheduling promise, not a memory limit: nothing stops a pod from using more
GPU memory than its share.

To run the same vLLM quickstart pod through KAI instead of the default scheduler,
add `schedulerName: kai-scheduler` and the queue label to its pod spec. The default
scheduler stays the default.

### Optional: enforced GPU-memory limits

`runai_kai_gpu_fractioning: true` turns on the gpu-fractioning operator, which
caps each pod's GPU memory. It is opt-in because it needs a GPU stack the
DeepOps defaults do not use:

- a GPU Operator at **`runai_gpu_operator_min_version`** (`roles/runai/defaults/main.yml`)
  or newer (check `gpu_operator_chart_version` in `roles/nvidia-gpu-operator/defaults/main.yml`
  for the DeepOps default), and
- an NVIDIA driver of major **`runai_gpu_fractioning_min_driver_major`** or newer on every
  GPU node. The DeepOps driver defaults meet it (R620: `nvidia_driver_branch` for the
  host driver, `gpu_operator_driver_version` for the GPU Operator's); a node kept on an
  older branch, such as R580 for GPUs older than Turing, does not.

In `platform` mode the GPU Operator's NRI plugin (`cdi.nriPluginEnabled`) must be off as well,
as its chart leaves it: Run:ai's fractions do not work beside it.

The role checks these and stops with an explanation if one is missing. It never
changes your driver or GPU Operator. Then verify the limits actually hold:

```bash
python3 scripts/validation/validate_runai.py --json --memory-enforcement
```

This also proves a pod inside its share completes and a pod that allocates past
its share is refused. In this mode pods ask for memory with the
`nvidia.com/container.<name>.gpu-memory.request` and `.limit` annotations; see the
[KAI GPU sharing guide](https://github.com/kai-scheduler/KAI-Scheduler/tree/v0.18.11/docs/gpu-sharing).

## Install the platform (experimental)

```yaml
runai_mode: platform
runai_platform_domain: "runai.example.com"
runai_platform_admin_user: "admin@example.com"
runai_platform_admin_password: "{{ vault_runai_admin_password }}"   # from an Ansible vault
```

```bash
ansible-playbook -l kube_control_plane playbooks/k8s-cluster/runai.yml
```

The role then:

1. checks the prerequisites above and stops with a pointer to the fix if one is missing;
2. installs the HAProxy ingress controller the Run:ai documentation uses
   (`ingress-nginx` has been retired upstream). Set
   `runai_platform_install_ingress: false` if your site already runs a controller
   (`scripts/k8s/deploy_ingress.sh` installs the same one) and set
   `runai_platform_ingress_class` to match;
3. creates the TLS secrets. With no certificate given it makes a local CA and a
   certificate for the domain (lab use); for a real site set
   `runai_platform_tls_cert_file`, `runai_platform_tls_key_file` and, if privately
   signed, `runai_platform_ca_file` (paths on the control-plane node);
4. installs the control plane, registers the cluster with it through its API, and
   installs the cluster chart with the short-lived install key the API returns.

### Reaching the control plane: LoadBalancer or Gateway API

`runai_platform_exposure` picks how traffic gets in. The default, `ingress`, is the
HAProxy path above and is unchanged.

**LoadBalancer.** With `runai_platform_ingress_service_type: LoadBalancer` (the
default) the role waits up to `runai_platform_address_timeout` seconds (300) for the
service to get an external address and uses it, instead of the node address, for the
hosts entry, the CoreDNS entry and the API helper. Install a load balancer first:
`./scripts/k8s/deploy_loadbalancer.sh` with an address pool in `config/helm/metallb-resources.yml` (copied from config.example
to change it)
([Load Balancer and Ingress](ingress.md)). If no address appears the role stops and says
so; set `runai_platform_ingress_ip` to use a fixed address instead.

**MetalLB L2 with IPVS kube-proxy.** Kubespray defaults to IPVS mode. Before
deploying the cluster, set the following in `config/group_vars/k8s_cluster.yml`:

```yaml
kube_proxy_strict_arp: true
```

On an existing cluster, edit the `kube-proxy` ConfigMap in `kube-system` and set
`ipvs.strictARP: true` inside its `config.conf`, then restart kube-proxy so every
instance loads the change. Keep the group variable above set as well so a later
Kubespray run preserves it. Without strict ARP, nodes can answer ARP for the
LoadBalancer address even when they are not the MetalLB L2 announcer, sending
traffic to the wrong node. This applies to both the ingress LoadBalancer and a
Gateway backed by a LoadBalancer service; see the
[upstream MetalLB requirement](https://metallb.io/installation/#preparation).

**26.11 validation scope.** The release validation uses kube-proxy in iptables
mode, not IPVS. IPVS operation relies on the strict ARP setting above; it is an
upstream MetalLB requirement, not a separately live-tested path for this release.

**Gateway API** (opt in). Set `runai_platform_exposure: gateway` to follow the
[Run:ai Gateway API guide](https://docs.nvidia.com/run-ai/self-hosted/v3.0/documentation/installation-and-configuration/config/networking/kubernetes-gateway-api).
The role then, instead of installing HAProxy:

1. installs the Gateway API CRDs (v1.4.0, standard channel) if none are present, and
   missing KGateway releases (`runai_gateway_controller_version`) in `kgateway-system`, recording ownership
   in per-release `deepops-runai-kgateway*` ConfigMaps. Existing unowned releases
   are not upgraded or adopted;
2. creates one `Gateway` (`runai-gateway`) in the Run:ai cluster namespace with a TLS
   listener for the domain, using the same certificate as the ingress path, and a
   `ListenerPolicy` that lets WebSockets through it (workload logs, terminals, notebooks);
3. installs the control plane and cluster with Ingress off and Gateway API on, pointing at
   that Gateway, and uses the Gateway's address for the lab DNS helpers.

KGateway is the controller in the guide, it is Apache-2.0 and conformant. DeepOps installs
its 2.4 line, as the 2.2 of the guide's example does not support Kubernetes 1.36. KGateway
is upgraded one minor version at a time, so the role refuses to take an installed 2.2 to
2.4: remove the platform and install it again. Any conformant
controller works: set `runai_gateway_install_controller: false` and
`runai_gateway_class` to its class; you then install it yourself, and let WebSockets
through as its documentation says. Workloads are served
under URL paths of the one domain (`runai_gateway_workload_routing: path`, the default).
`host` gives each workload a sub-domain: it needs wildcard DNS and a certificate that covers
`*.<domain>` (the generated lab certificate does).

Uninstall (`runai_state=absent`, without needing to repeat the exposure option)
removes the Gateway and discovers the ownership records. It removes owned KGateway
releases and Gateway API CRDs only when no remaining Gateway, route or KGateway
policy depends on them. Pre-existing releases and CRDs are preserved. The controller
namespace is left in place because it may contain unrelated resources; an empty
namespace alone is not an uninstall failure. `--verify-uninstalled` detects remaining
ownership records and annotated CRDs, including resources retained for other users.
To switch
between `ingress` and `gateway`, uninstall first and install again. Prove the path with
`--exposure gateway` (or `ingress`) in the validator below.

**Names.** `runai_platform_domain` must resolve to the ingress address from the
nodes and from wherever you browse. Without DNS (a lab), set
`runai_platform_manage_hosts_entry: true` (hosts-file line on the control-plane
node) and `runai_platform_coredns_rewrite: true` (in-cluster name). Kubespray owns
the CoreDNS settings and overwrites the rewrite on its next run; for a lasting entry
set Kubespray's `dns_etchosts` instead.

Check it (the admin credentials go in the environment, never on the command line):

```bash
RUNAI_USERNAME=admin@example.com RUNAI_PASSWORD='...' \
  python3 scripts/validation/validate_runai.py --json --mode platform \
  --platform-domain runai.example.com --ca-file /opt/deepops/runai/ca.pem \
  --create-project deepops-validate --exposure ingress
```

The result includes `exposure_reached` (`ingress`, `gateway` or `unknown`): the path that
owns the address the validator connected to, linked to an Ingress for the platform
domain or an HTTPRoute for that domain and its referenced Gateway in the Run:ai
namespaces. Node addresses require a NodePort ingress service; a LoadBalancer does
not claim every node address. Ambiguous or unlinked addresses report `unknown`.
Override `--cp-namespace` and `--cluster-namespace` if using non-default namespaces.
`--exposure ingress|gateway` makes `ok` false
if the control plane was reached any other way, so a Gateway install that quietly still
answers through the old ingress cannot pass. For the Gateway install use `--exposure gateway`.

In platform mode, pods must be submitted in a Run:ai project's namespace and use
that project's queue. The validator does this itself: `--create-project deepops-validate`
creates that project through the API (one GPU of quota in the first node pool), runs the
whole-GPU and half-GPU checks with `runai-scheduler` in a uniquely named namespace the
validator creates first and binds the project to, then deletes the project and that namespace (by UID). With that flag `"ok": true` also requires the project to
have been created and deleted. GPU jobs run only after the namespace still has the UID the validator recorded and Run:ai's
project label. The validator never reuses an existing namespace and never deletes one it did not create, so platform mode needs `--create-project NAME`
(a name not in use) or `--skip-gpu-jobs` (control-plane and scheduler checks only). Beyond what the validator checks, DeepOps
does not configure projects, users or quotas; use the Run:ai documentation.

**Known limit (live test, 26.11):** on a one-machine test cluster with an A100, the cluster
reported Connected, the whole-GPU pod ran under `runai-scheduler`, and the project was created
and deleted through the API, but two half-GPU pods stayed Pending (the scheduler said only
"Unschedulable"; the cause is not proven, GPU fractioning is off by default in this role
because the chart's fractioning needs a newer GPU software stack). The half-GPU check is
therefore not proven in platform mode. Pass `--skip-fractions` with `--create-project` to
skip it; the result then shows `"fraction_job_skipped": true` so the skip is never silent.

Run:ai 3.0 releases often. Keep `runai_chart_version` pinned and refresh it on
purpose.

## Remove it

```bash
ansible-playbook -l kube_control_plane playbooks/k8s-cluster/runai.yml -e runai_state=absent
python3 scripts/validation/validate_runai.py --json --verify-uninstalled
```

The second command passes only if no `kai-scheduler`, `kai-resource-reservation`
or `runai*` namespace or Helm release remains. The charts leave some namespaces
and custom resource definitions behind on purpose; the role removes the
namespaces. Add `-e runai_uninstall_remove_crds=true` to remove the definitions
too (this deletes any queues and projects still defined).

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Role stops: "No node advertises nvidia.com/gpu" | GPU stack not ready. Install the GPU Operator and wait for the node to report GPUs. |
| Role stops: "ships its own KAI" | Both modes are installed. Remove one first. |
| Role stops: GPU Operator or driver version | Fractioning prerequisites missing; see above. |
| Pod stays `Pending` with `schedulerName: kai-scheduler` | No queue label, or the queue does not exist: `kubectl get queues.scheduling.run.ai`. |
| A half-GPU pod is rejected | It also asks for a whole `nvidia.com/gpu`, or the fraction is not between 0 and 1. |
| Validator: scheduler deployments missing | The KAI operator is still starting. Wait a minute and rerun. |
| Role stops: "No external address" | The LoadBalancer or Gateway got no address. Deploy a load balancer (`scripts/k8s/deploy_loadbalancer.sh`) or use `NodePort` / `runai_platform_ingress_ip`. |
| Platform validator: control plane unreachable | The domain does not resolve to the ingress address, or the CA is not trusted: pass `--ca-file` and `--resolve-ip`. |
