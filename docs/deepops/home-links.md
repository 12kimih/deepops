# Home links

`roles/home_links` keeps what programs fill in people's homes on the host's data disk.
Each entry of `home_links_entries` (default `.cache` and `.local`) in a person's home is a
link to `<home_links_root>/<login>/<entry>`. The home stays on the system disk with what
people write there themselves; caches, the installs of one's own (`pip install --user`,
`uv tool`, `~/.local/bin`) and programs' state neither fill the system disk nor wait on it.

Switch: `server_enable_home_links` (`slurm_enable_home_links` on a Slurm cluster), off by
default. Playbook: `playbooks/generic/home-links.yml`. The work is `cluster_tools.home_links`,
run at the deploy and every `home_links_interval` (1 hour) by `home-links.timer`.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `home_links_root` | none (required) | the directory of the data filesystem that holds a directory per login: the host's fastest disk, the largest of those (an SSD before a hard disk); per host in `host_vars` |
| `home_links_entries` | `[.cache, .local]` | the names in a home kept there |
| `home_links_reserve` | `0.05` | the fraction of the data filesystem a move leaves free |
| `home_links_interval` | `1h` | how often new accounts get their links and waiting entries move |
| `home_links_read_iops` | `{}` (uncapped) | the most reads a second a move makes on each filesystem's disk (`{"/home": 2000}`), as `disk_quota_scan_read_iops` |

## What a run does

Every account with a person's UID (`login.defs` `UID_MIN` to `UID_MAX`, none of deepops'
service accounts: `cluster_tools.accounts`) whose home is on
a filesystem of the host is read; a home on NFS or another shared filesystem is left
alone, as a link there would lead to each host's own disk. Each entry is one of:

| State | What it is | What a run does |
|---|---|---|
| `linked` | a link to its place, by where it leads | nothing |
| `made` | missing | makes the directory and the link |
| `moved` | a directory | moves its content (joined with what the place held already, the newer of two files kept) and puts the link in its place |
| `waiting` | a directory a process uses (working directory, an open or mapped file), one in a container too, or one bound into a container | nothing; a later run moves it |
| `no_room` | a directory the data filesystem has no room for, its reserve kept | nothing |
| `conflict` | the entry is a link elsewhere (a place the person chose) or no directory, or `<root>/<login>` or its entry is not the person's own directory | nothing: a person judges |

A move copies the directory beside its place, renames it into place, renames the entry
aside, makes the link, copies what was written into the old directory meanwhile (newer
files only), and removes the old one. The entry is untouched until the swap, and a move
cut short (the entry's `.home-links-old` beside it) is finished by the next run.
Everything in a person's directories is done as that person (`setpriv`); root only reads
the accounts and the processes and makes `<root>/<login>` (mode 0700) where it is missing.

## Reading it

- `sudo home-links plan` lists every entry that is not `linked`, with why, and changes
  nothing.
- `home_links_entries{state}` counts the entries by state; `home_links_last_success_timestamp_seconds`
  is the last run.
- `validate_user_paths.py` (step `home_links`), run as a person, proves their entries are
  links to their own writable directories.

Removing the component (`-e home_links_state=absent`, or its switch off) removes the
timer and the command; the links and what they lead to are people's files and stay.
