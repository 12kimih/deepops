# Deploying through an HTTP proxy

Where hosts reach the Internet only through a proxy, DeepOps needs it in two places. Both
take the same three values: `http_proxy`, `https_proxy` and `no_proxy`.

`no_proxy` lists what must be reached directly, comma-separated: the cluster's own
addresses and names, above all. `kubectl` speaks HTTP to the API server, so a control-plane
address missing from it sends the cluster's own traffic to the proxy.

## 1. The provisioning machine

Set them in the shell that runs `scripts/setup.sh` and the other tools, whose downloads
then go through the proxy (`setup.sh` hands them to the commands it runs as root). In
`~/.profile` they are there at every login:

```bash
export http_proxy="http://10.0.2.5:3128"
export https_proxy="http://10.0.2.5:3128"
export no_proxy="localhost,cluster.local,127.0.0.1,::1,10.0.2.10,10.0.2.20,10.0.2.30"
```

The scripts under `scripts/k8s/` take them from the shell too.

## 2. The playbooks

They do not read the shell's. Set the same values in `config/group_vars/all.yml`, where
commented examples are:

```yaml
http_proxy: http://10.0.2.5:3128
https_proxy: http://10.0.2.5:3128
no_proxy: localhost,cluster.local,127.0.0.1,::1,10.0.2.10,10.0.2.20,10.0.2.30
proxy_env:
  http_proxy: '{{ http_proxy }}'
  https_proxy: '{{ https_proxy }}'
  no_proxy: '{{ no_proxy }}'
```
