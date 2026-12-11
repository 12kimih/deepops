# Syslog

Centralized logging with syslog

- [Syslog](#syslog)
  - [Introduction](#introduction)
    - [The syslog server on Rocky Linux](#the-syslog-server-on-rocky-linux)
  - [Using an external syslog server](#using-an-external-syslog-server)

## Introduction

Both the Slurm and Kubernetes cluster playbooks include a minimal implementation of centralized cluster logging using rsyslog.

Rsyslog was selected for the minimal cluster logging implementation in order to provide a light-weight solution using software already installed on the nodes. This ensures that logs are recorded in one place, making it easier to debug node-specific issues even in the case where the nodes are down or non-responsive. However, for a more full-featured logging solution with search and visualization capabilities, consider a site-managed log stack; for Kubernetes clusters, see the Helm-based procedure in [logging](../k8s-cluster/logging.md).

In the syslog-based implementation, the first cluster management node is selected as a syslog server and listens on `rsyslog_server_tcp_port` (TCP) for connections. The remaining nodes in the cluster then forward their logs to the selected syslog server over TCP, through a queue that spills to disk (bounded by `rsyslog_client_queue_max_disk`) while the server is away, so a server restart loses nothing. Log files for remote nodes are stored on the syslog server in node-specific files under `/var/log/deepops-hosts`, named after the host the connection came from (never the host name a message claims), one folder per day, at most `rsyslog_server_file_max_size` per host and day, and removed once last written more than `rsyslog_log_retention_days` ago.

On Slurm clusters, the Slurm daemon logs are additionally ingested by rsyslog and forwarded to the syslog server. On Kubernetes clusters, the Kubelet logs are already included in the syslog feed.

### The syslog server on Rocky Linux

The server is the distribution's rsyslog there too (`dnf install rsyslog`), with the
listener as a drop-in in `/etc/rsyslog.d`. Two things of the host differ from Ubuntu:

- **SELinux stays enforcing.** rsyslogd may listen on 514/tcp as the policy ships
  (`rsh_port_t`, which `syslogd_t` may bind), so the default port needs nothing. Another
  `rsyslog_server_tcp_port` must be a syslog port of the policy
  (`semanage port -l | grep syslogd_port_t`), or be added to it first:
  `sudo semanage port -a -t syslogd_port_t -p tcp <port>`. Otherwise the listener cannot
  bind, and the role's check that it accepts connections fails the run.
- **firewalld filters port 514.** Its default zone, `public`, lets in only ssh, cockpit
  and dhcpv6-client, so the clients' connections are rejected until the port is opened.
  Open it to the cluster's own networks alone (`cluster_trusted_sources`, the senders the
  listener accepts), one rule per network:

  ```bash
  sudo firewall-cmd --permanent --zone=public \
    --add-rich-rule='rule family="ipv4" source address="<cluster-network>/<prefix>" port port="514" protocol="tcp" accept'
  sudo firewall-cmd --reload
  ```

  Use the zone the host's interface is in (`firewall-cmd --get-active-zones`). The role
  does not open it: inbound filtering is the site's.

## Using an external syslog server

If your site already includes a syslog server, you can forward your logs there using the following variables:

- On Slurm: set `slurm_enable_rsyslog_server: false` and `slurm_enable_rsyslog_client: true`
- On Kubernetes: set `kube_enable_rsyslog_server: false` and `kube_enable_rsyslog_client: true`
- Set `rsyslog_client_tcp_host` to the hostname or IP address of your syslog server
- Set `rsyslog_client_tcp_port` to the port your syslog server listens on for TCP logs
