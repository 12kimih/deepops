# Syslog

Centralized logging with syslog

- [Syslog](#syslog)
  - [Introduction](#introduction)
  - [Using an external syslog server](#using-an-external-syslog-server)

## Introduction

Both the Slurm and Kubernetes cluster playbooks include a minimal implementation of centralized cluster logging using rsyslog.

Rsyslog was selected for the minimal cluster logging implementation in order to provide a light-weight solution using software already installed on the nodes. This ensures that logs are recorded in one place, making it easier to debug node-specific issues even in the case where the nodes are down or non-responsive. However, for a more full-featured logging solution with search and visualization capabilities, consider a site-managed log stack; for Kubernetes clusters, see the Helm-based procedure in [logging](../k8s-cluster/logging.md).

In the syslog-based implementation, the first cluster management node is selected as a syslog server and listens on `rsyslog_server_tcp_port` (TCP) for connections. The remaining nodes in the cluster then forward their logs to the selected syslog server over TCP, through a queue that spills to disk (bounded by `rsyslog_client_queue_max_disk`) while the server is away, so a server restart loses nothing. Log files for remote nodes are stored on the syslog server in node-specific files under `/var/log/deepops-hosts`, named after the host the connection came from (never the host name a message claims), one folder per day, at most `rsyslog_server_file_max_size` per host and day, and removed once last written more than `rsyslog_log_retention_days` ago.

On Slurm clusters, the Slurm daemon logs are additionally ingested by rsyslog and forwarded to the syslog server. On Kubernetes clusters, the Kubelet logs are already included in the syslog feed.

## Using an external syslog server

If your site already includes a syslog server, you can forward your logs there using the following variables:

- On Slurm: set `slurm_enable_rsyslog_server: false` and `slurm_enable_rsyslog_client: true`
- On Kubernetes: set `kube_enable_rsyslog_server: false` and `kube_enable_rsyslog_client: true`
- Set `rsyslog_client_tcp_host` to the hostname or IP address of your syslog server
- Set `rsyslog_client_tcp_port` to the port your syslog server listens on for TCP logs
