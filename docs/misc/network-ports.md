# Network Ports

Requirements for open network ports

- [Network Ports](#network-ports)
  - [Kubernetes deployments](#kubernetes-deployments)
  - [Slurm deployments](#slurm-deployments)
  - [Ports deepops configures](#ports-deepops-configures)
  - [Ports kept for deepops' services](#ports-kept-for-deepops-services)

DeepOps can be used to deploy a wide variety of network services, many of which are highly customizable, or which can be enabled or disabled for any given cluster deployment.
Additionally, for performance reasons, we typically test DeepOps in an environment where no host-based firewall restricts traffic _between_ cluster nodes.
(Though a firewall may be used to manage external access to the cluster.)

Because of this, we don't currently maintain a comprehensive list of network ports used by the software that DeepOps deploys.
The best way to obtain a comprehensive list of open ports is to deploy first in a test environment
and check what ports are required for the particular set of software you wish to deploy.

This page documents a subset of commonly required ports, either by linking to documentation for the software components (e.g., Slurm and Kubernetes),
listing known ports for major services such as NFS,
or listing known ports that we configure within DeepOps itself.

## Kubernetes deployments

- [Kubernetes Ports and Protocols](https://kubernetes.io/docs/reference/ports-and-protocols/)
- SSH (all hosts): 22/tcp
- NFS:
  - All hosts: 111/tcp, 111/udp
  - NFS server: 2049/tcp, 2049/udp
  - [NFS firewall guide](https://tldp.org/HOWTO/NFS-HOWTO/security.html#FIREWALLS)
- The ports deepops' roles configure (the registries, rsyslog): [below](#ports-deepops-configures)
- Monitoring
  - Prometheus, Grafana and Alertmanager web interfaces: the `nodePort` each service
    has in `config/helm/monitoring.yml` (Kubernetes NodePorts)
  - Prometheus node exporter: 9100/tcp (the monitoring chart's default)
  - DCGM exporter: 9400/tcp (the GPU Operator's default)

## Slurm deployments

- [Slurm Network Configuration Guide](https://slurm.schedmd.com/network.html)
- SSH (all hosts): 22/tcp
- NFS:
  - All hosts: 111/tcp, 111/udp
  - NFS server: 2049/tcp, 2049/udp
  - [NFS firewall guide](https://tldp.org/HOWTO/NFS-HOWTO/security.html#FIREWALLS)
- The ports deepops' roles configure: [below](#ports-deepops-configures)
- On Rocky Linux, firewalld's default zone lets none of deepops' ports in from other hosts; how to
  open an exporter's port to the Prometheus host alone:
  [Slurm Monitor](../slurm-cluster/slurm-monitor.md#node-exporter-on-rocky-linux)

## Ports deepops configures

Each is its role's default; config can change it, and a role runs only where its
component is placed:

<!-- BEGIN GENERATED: ports -->
| Port | Setting | Role |
|---|---|---|
| 22/tcp | `node_recovery_ssh_port` | `node_recovery` |
| 389/tcp | `grafana_ldap_port` | `grafana` |
| 443/tcp | `web_gateway_port` | `web_gateway_defaults` |
| 511/tcp | `warewulf_wwclient_port` | `warewulf` |
| 514/tcp | `rsyslog_client_tcp_port` | `rsyslog_client` |
| 514/tcp | `rsyslog_server_tcp_port` | `rsyslog_defaults` |
| 587/tcp | `cluster_mail_smtp_port` | `deploy_defaults` |
| 3000/tcp | `grafana_port` | `prometheus_paths` |
| 3128/tcp | `nginx_docker_cache_port` | `nginx_docker_cache_defaults` |
| 4444/tcp | `galera_sst_port` | `galera_defaults` |
| 4567/tcp | `galera_port` | `galera_defaults` |
| 4568/tcp | `galera_ist_port` | `galera_defaults` |
| 5000/tcp | `standalone_container_registry_port` | `standalone_container_registry_defaults` |
| 6817/tcp | `slurm_slurmctld_port` | `slurm_paths` |
| 6818/tcp | `slurm_slurmd_port` | `slurm_paths` |
| 6819/tcp | `slurm_slurmdbd_port` | `slurm_paths` |
| 6820/tcp | `slurm_slurmdbd_proxy_port` | `slurm_paths` |
| 8080/tcp | `slurm_exporter_port` | `prometheus-slurm-exporter` |
| 9090/tcp | `prometheus_port` | `prometheus_paths` |
| 9093/tcp | `alertmanager_port` | `prometheus_paths` |
| 9094/tcp | `alertmanager_cluster_port` | `prometheus_paths` |
| 9100/tcp | `node_exporter_port` | `prometheus_paths` |
| 9290/tcp | `ipmi_exporter_port` | `prometheus_paths` |
| 9400/tcp | `dcgm_exporter_port` | `prometheus_paths` |
| 9428/tcp | `log_search_port` | `prometheus_paths` |
| 10901/tcp | `thanos_sidecar_grpc_port` | `prometheus_paths` |
| 10902/tcp | `thanos_sidecar_http_port` | `prometheus_paths` |
| 10903/tcp | `thanos_query_grpc_port` | `prometheus_paths` |
| 10904/tcp | `thanos_query_http_port` | `prometheus_paths` |
| 31500/tcp | `container_registry_node_port` | `k8s-internal-container-registry` |
<!-- END GENERATED: ports -->

## Ports kept for deepops' services

A port a deepops service listens on is never a person's, also while the service is down.
`roles/service_ports_defaults` names them once, by the settings above
(`service_ports`): on each host the ports of the components it has, sshd's, and Slurm's
on the Slurm hosts (`service_ports_reserved`).

- `roles/node_user_policy` (every host) drops what a person's socket (a UID from
  `people_uid_min` to `people_uid_max`, but deepops' service accounts in that range,
  `system_account_uids`: a login, a user unit, a Slurm job) sends from those
  ports (nftables table `inet node_user_policy`), so a person's server there answers no
  one, and keeps them out of the ports the kernel hands out
  (`net.ipv4.ip_local_reserved_ports`).
- `roles/container_service` stops a person's process (the same UIDs) that holds its
  service's port before the service starts and before its health check: a user unit is disabled and stopped
  through the person's manager (`systemctl --user -M <user>@ disable --now`), any other
  process terminated. Each is named in the run's warnings; `--check` names what it would
  stop. A system service on the port fails the run: an administrator moves one of them.

A new service port is a `*_port` setting and an entry of `service_ports`;
`tests/service-ports` fails until it is one or says why not.
