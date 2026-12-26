# Status mail

The status mail (`roles/status_mail`, `cluster_tools.status_mail`) sends the cluster's
state once a day to people who do not read the alert channel, a hardware vendor for one.
It runs on the first controller and reads everything from Prometheus, so it says what
the alerts and the dashboards say and logs in to no host.

## Turn it on

```yaml
slurm_enable_status_mail: true
status_mail_recipients: [ops@example.org]
cluster_mail_smtp_host: smtp.example.org
cluster_mail_smtp_user: cluster@example.org
cluster_mail_smtp_password: !vault ...  # scripts/deepops/vault_set.py
```

It needs the monitoring stack (`slurm_enable_monitoring`). Deploy
`playbooks/slurm-cluster/status-mail.yml` with `-l` set to the first controller. The mail
server's settings (`cluster_mail_smtp_*`, `cluster_mail_sender` in
`roles/deploy_defaults`) are the ones the usage bill is sent with too. The mail is in
Korean, as the bill is.

## What it says

| Part | From |
|---|---|
| The verdict: normal, warning or critical | The alerts firing now; the worst decides |
| Each alert's title with its first summaries, each since when | Prometheus' alerts, warning and critical. The info ones, and what is a person's own state (a refused login, a process a rule ended), are left out |
| Storage | The shared filesystems, then `status_mail_mounts` of every machine that is no compute node: size, use, files |
| Slurm | Nodes by state, jobs running and pending |
| Machines that are no compute node | Whether each answers, load, memory, time since boot |
| GPU nodes | GPUs read of those expected, their temperature, GPUs allocated, active InfiniBand links, wall power |

It has no thresholds of its own: what counts as a problem is an alert's to say
([Alerts](alerts.md)), so the mail and the alert channel never disagree.

## When something is wrong

- **Prometheus gives no answer**: the mail goes out all the same, critical, and names the
  parts it could not read.
- **The mail cannot be sent** (the server refuses the login, no way out): the unit
  `status-mail.service` fails and stays failed until the next run, and
  HostSystemdUnitFailed names it.
- **No mail at all**: the controller was down at `status_mail_schedule`. The timer is
  persistent, so it goes once the controller is back.

Write today's without sending it, and read the page:

```bash
sudo /usr/local/sbin/status-mail /etc/status-mail.json --dry-run
sudo cat /var/lib/status-mail/latest.html
```
