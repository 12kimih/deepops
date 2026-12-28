# Ingress

Load Balancer and Ingress

- [Ingress](#ingress)
  - [Introduction](#introduction)
  - [Load Balancer](#load-balancer)
  - [Ingress controller](#ingress-controller)

## Introduction
Kubernetes provides a variety of mechanisms to expose pods in your cluster to external networks.
Two key concepts for routing traffic to your services are:

- [Load Balancers](https://kubernetes.io/docs/concepts/services-networking/#loadbalancer), which expose an external IP and route traffic to one or more pods inside the cluster.
- [Ingress controllers](https://kubernetes.io/docs/concepts/services-networking/ingress/), which provide a mapping between external HTTP routes and internal services.
  Ingress controllers are typically exposed using a Load Balancer external IP.

DeepOps provides scripts you can run to configure a simple Load Balancer and/or Ingress setup:

## Load Balancer

[MetalLB](https://metallb.io/) answers on layer 2 for addresses of your own network. Copy
`config.example/helm/metallb-resources.yml` to `config/helm/` and set its `IPAddressPool` to addresses
nothing else uses, the nodes' own excluded. The chart's values are `metallb.yml` beside it; a file of that
name in `config/helm/` lies over it, so give yours only what differs. Two of them hold the layer 2 setup
together, so change them only as you change that:

| Value | What it is for |
|---|---|
| `frrk8s.enabled: false`, `speaker.frr.enabled: false` | Without them the chart runs BGP daemons on every node, which layer 2 does not use. Turn the first on to announce by BGP |
| `speaker.ignoreExcludeLB: true` | Without it no control-plane node announces an address, and where those are the only nodes no address answers (below) |

Then run:

```bash
./scripts/k8s/deploy_loadbalancer.sh
```

- With kube-proxy in IPVS mode, Kubespray's default, MetalLB needs strict ARP. `config.example` sets `kube_proxy_strict_arp: true`, so a cluster DeepOps makes has it. On one without it the script stops and prints the commands that turn it on.
- The nodes reach each other on port 7946, TCP and UDP, by which they agree on who answers.
- The addresses are announced from every node, the control-plane nodes included. kubeadm labels those `node.kubernetes.io/exclude-from-external-load-balancers`, and MetalLB by itself announces nothing from a node so labelled: on a small cluster whose control-plane nodes are its only nodes, every service would have an address and none would answer. The values therefore set `speaker.ignoreExcludeLB: true`. On a cluster with nodes enough, take it out of your copy of `metallb.yml` to keep that traffic off the control plane.

A second run changes nothing. An installation at an older chart version is upgraded and keeps its pools: the
pool file is applied only where the cluster has none, so change a pool with `kubectl`. While the speakers
restart, an address may go unanswered for some seconds.

## Ingress controller

The script installs [HAProxy's Ingress controller](https://www.haproxy.com/documentation/kubernetes-ingress/),
on ports 80 and 443 of the control-plane nodes:

```bash
./scripts/k8s/deploy_ingress.sh
```

Where MetalLB is installed it also gets an address of the pool (`workloads/examples/k8s/ingress-loadbalancer.yml`);
else its service is on node ports (`ingress-nodeport.yml` beside it). To use your own chart values, set
`HELM_INGRESS_CONFIG` to their path. An Ingress names the class `haproxy`:

```yaml
spec:
  ingressClassName: haproxy
```

**A cluster that runs Ingress NGINX.** DeepOps installed that controller until 26.11. It is
[retired](https://www.kubernetes.io/blog/2025/11/11/ingress-nginx-retirement/) and gets no security fixes. The
script finds it, prints the steps to replace it, and removes nothing itself: give your Ingress objects the class
`haproxy`, translate their `nginx.ingress.kubernetes.io/` annotations to
[HAProxy's](https://www.haproxy.com/documentation/kubernetes-ingress/community/configuration-reference/ingress/),
uninstall the old release, and run the script.

---

The different examples and optional services included with DeepOps may use different mechanisms to provide external access.
Depending on the config, each may:

- Use an Ingress to get an HTTP route on the shared address of the Ingress controller.
- Use the Load Balancer directly and get their own external IP.
- Use a [NodePort](https://kubernetes.io/docs/concepts/services-networking/#nodeport) config to expose themselves via a local port on the actual nodes.

For more detail on Kubernetes networking, and the different ways that services can be accessed, see the [official documentation on service networking concepts](https://kubernetes.io/docs/concepts/services-networking/).
