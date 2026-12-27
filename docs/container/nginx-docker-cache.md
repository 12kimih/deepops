# NGINX Docker Cache

NGINX-based Container Registry Caching Proxy

- [NGINX Docker Cache](#nginx-docker-cache)
  - [Overview](#overview)
    - [Security considerations](#security-considerations)
  - [Deploying the caching proxy](#deploying-the-caching-proxy)
    - [Configuration variables](#configuration-variables)
    - [Configuring a pre-generated CA](#configuring-a-pre-generated-ca)
    - [Server deployment](#server-deployment)
    - [Configuring Docker clients](#configuring-docker-clients)
    - [Configuring Enroot clients](#configuring-enroot-clients)

## Overview

Running container-based workloads on large compute clusters will generally require every node to pull a copy of the container image from the container registry.
However, many container images are very large, especially for deep learning or HPC development.
Pulling many copies of the same large container can therefore lead to saturating the connection to the registry, especially when the registry is only reachable over the outbound Internet connection.
If the registry is local, and the network connection is not the bottleneck, this can also lead to heavy load on the registry server itself!

In order to reduce this load, DeepOps includes a playbook to deploy a caching HTTP proxy based on [rpardini/docker-registry-proxy](https://github.com/rpardini/docker-registry-proxy).
This proxy can be configured to cache container pulls from specific container registries, and caches containers on a per-layer basis.
Following the first pull from an upstream container registry, subsequent pulls will only fetch from the proxy, reducing the number of pulls that need to hit the upstream registry.

### Security considerations

Note that in order to successfully proxy HTTPS container registries, the caching proxy deployed by this playbook implements a "person-in-the-middle" HTTPS proxy.
This requires the proxy to use its own Certificate Authority (CA) to generate certificates which masquerade as the upstream registry.
The cluster nodes must then have the proxy's CA certificate added to their trusted store.

Because using this proxy requires that the nodes be configured to explicitly trust the proxy CA certificate, we believe this is a reasonable solution for a caching proxy.
However, those using this feature should ensure this mechanism fits their security policy, and may choose to implement additional logging or auditing around the use of this proxy.

## Deploying the caching proxy

### Configuration variables

The full list of variables is in [roles/nginx-docker-registry-cache/defaults/main.yml](../../roles/nginx-docker-registry-cache/defaults/main.yml) (the proxy), [roles/nginx-docker-registry-cache-client/defaults/main.yml](../../roles/nginx-docker-registry-cache-client/defaults/main.yml) (the clients) and [roles/nginx_docker_cache_defaults/defaults/main.yml](../../roles/nginx_docker_cache_defaults/defaults/main.yml) (what both read).

The following variables are the most common configuration you may want to adjust:

| Variable                                   | Default value                            | Description                                                                   |
| ------------------------------------------ | ---------------------------------------- | ----------------------------------------------------------------------------- |
| `nginx_docker_cache_image`                 | see [the version table](../deepops/versions.md) | Container image used to deploy the proxy                                      |
| `nginx_docker_cache_registry_string`       | `"registry.k8s.io quay.io gcr.io nvcr.io"` | Space-separated list of registries to proxy (`k8s.gcr.io` has been frozen since 2023; Kubernetes images come from `registry.k8s.io`) |
| `nginx_docker_cache_manifests`             | `"false"`                                | Flag to determine whether to cache image manifests                            |
| `nginx_docker_cache_manifest_default_time` | "1h"                                     | If manifests are cached, time to cache them                                   |
| `nginx_docker_cache_host`                  | the first host running the proxy         | The proxy clients pull through; by default the first `slurm-cache` host where the cache component is installed |
| `nginx_docker_cache_dockerd_clients`       | `true`                                   | Flag to determine whether `dockerd` should be configured to use the proxy     |
| `nginx_docker_cache_ca`                    | not configured by default                | Specifies file paths for CA certificate and key, if you supply these yourself |

### Configuring a pre-generated CA

By default, the proxy will generate a CA certificate and key on its first run, and make the certificate available for clients to download.
This is usually the fastest way to get up and running, but means that if you fully re-deploy the proxy server, you may need to re-download the CA certificate on the clients.

If you choose, you can instead provide a pre-generated CA certificate and key and specify these be used.
A sample script for generating the key and certificate can be found in [scripts/nginx-docker-cache/gen-ca.sh](../../scripts/nginx-docker-cache/gen-ca.sh): `gen-ca.sh [OUTPUT_DIR]` writes `ca.crt` and `ca.key` (the key mode 0600) into OUTPUT_DIR, by default a new private directory from `mktemp -d`. The key carries the fixed passphrase the proxy image expects, so treat the key file itself as the secret.

To specify the CA certificate and key which you wish to use, set the following variable:

```yaml
nginx_docker_cache_ca:
  crt: "/path/to/ca.crt"
  key: "/path/to/ca.key"
```

This set of files will then be used for both the server and the clients.

### Server deployment

Set `slurm_enable_nginx_docker_cache: true` and add the host that runs the proxy to the `slurm-cache` group in the inventory; the Slurm deploy then runs the proxy there and points every `slurm-node` host's Docker at it. Turning the switch off removes the proxy and the clients' settings at the next deploy (the mirror cache stays). To deploy only the proxy, run:

```bash
ansible-playbook playbooks/container/nginx-docker-registry-cache-server.yml
```

The proxy listens on `nginx_docker_cache_port` (3128) of the host's cluster address (`cluster_address`, [the cluster's networks](../slurm-cluster/egress-policy.md)), or of every address where `cluster_networks` is empty. Its port is one Docker publishes; `ingress_policy` lets the cluster's own sources reach it, as any port of the host ([Container ports](../slurm-cluster/egress-policy.md#container-ports)). The container has a network of its own and leaves the host's 80 and 443 to others, such as the web gateway. It resolves names by the host's resolvers; where those are on loopback alone (`roles/dns_resolver`), by `dns_resolver_upstreams`, and by Google's (Docker's default) where that is empty.

### Configuring Docker clients

Docker on the client nodes pulls through the proxy when the component is on: set `slurm_enable_nginx_docker_cache: true` (the clients are the `slurm-node` hosts, the proxy the `slurm-cache` group; `nginx_docker_cache_dockerd_clients: false` leaves dockerd out), then run:

```bash
ansible-playbook -l <nodes> playbooks/container/nginx-docker-registry-cache-client.yml
```

### Configuring Enroot clients

To configure client nodes using Enroot for container pulls, add the following line to the `enroot_config` variable (enroot.conf's `NAME value` form, as the role's own lines):

```bash
https_proxy http://<proxy-hostname>:3128/
```

Where `<proxy-hostname>` is the name of the host where you're running the proxy.

Then run:

```bash
ansible-playbook -l <nodes> playbooks/container/nginx-docker-registry-cache-client.yml
ansible-playbook -l <nodes> playbooks/container/enroot.yml
```
