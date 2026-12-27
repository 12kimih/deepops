<!-- Vendored into DeepOps from DeepOps/ansible-role-chrony, a fork of unxnn/ansible-role-chrony (its LICENSE kept), at commit c95f84431c8c3ed693e88b35c87edf792fcf152f (meta/.galaxy_install_info), since rewritten. -->
# deepops_chrony

Time sync with chrony (chrony.conf(5)), as a deepops component: `chrony_install` in
roles/deploy_defaults switches it, `deepops_component_removals` removes it on Ubuntu 24.04
(the OS's own time service takes over; docs/deepops/component-state.md). On Ubuntu 26.04
and Rocky Linux chrony is the OS's own time service, and its removal is refused.

Every host takes time from `chrony_upstream`, or, with `chrony_serve_hosts` set, only
those hosts do and serve it to `chrony_serve_networks`; every other host then takes
time from them by their address inside the cluster. A serving host that loses all
upstream sources keeps serving (orphan mode), so the cluster stays in step. A client
follows the serving hosts alone: it needs three to outvote one serving wrong time, and
four to do so with one down (RFC 8633's four sources, as the Rocky Linux chrony guide
explains them).

| Variable | Default | Meaning |
|----------|---------|---------|
| `chrony_state` | `present` | present, absent or kept; a deploy sets it |
| `chrony_service_state` / `_enabled` | `started` / `true` | the service |
| `chrony_upstream` | three `pool N.pool.ntp.org` lines | chrony.conf source lines |
| `chrony_serve_hosts` | `[]` | inventory hosts that serve the rest |
| `chrony_serve_networks` | `cluster_trusted_sources` | whom a serving host answers |
| `chrony_serve_orphan_stratum` | `10` | stratum served with no upstream left |
| `chrony_config_logdir` | `/var/log/chrony` | chrony's log directory |

The configuration keeps the distribution's drop-in directories (`confdir` and
`sourcedir` on Ubuntu; Rocky Linux's chrony.conf has none), its key file where it names
one, and the leap seconds from the time zone database (`leapsectz right/UTC`, on Ubuntu
26.04 and Rocky Linux 10 `leapseclist`). The time servers Ubuntu 26.04's package would add
in `sources.d` (Ubuntu's own, over NTS) are left out by the package's own question; a site
that wants them names them in `chrony_upstream`. The NTP servers DHCP hands out (`sourcedir /run/chrony-dhcp`)
are read where a host takes time from `chrony_upstream`, never by a host that takes it
from `chrony_serve_hosts`. A serving host opens firewalld's `ntp` service where firewalld
is installed. On Rocky Linux ntpsec's `ntpd` and `systemd-timesyncd`, where installed,
are stopped and masked; on Ubuntu apt takes them out. The time zone is roles/locale's
(`locale_timezone`).

## License

MIT
