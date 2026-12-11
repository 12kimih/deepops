# Managing private cluster config in a public DeepOps fork

If you maintain a **public** DeepOps fork but run a **private** cluster, your
site-specific settings (real inventory/IPs, `NodeName=` hardware lines, NFS exports,
usernames, secrets) must never be committed to the public repo. DeepOps is already
wired for exactly this -- no `.gitignore` or `ansible.cfg` changes are needed.

How it works (already in the repo):

- `.gitignore` ignores `/config*/` but keeps `!/config.example/` -- so `config/` is
  invisible to git while the `config.example/` **template** is tracked.
- `ansible.cfg` points `inventory = ./config/inventory,...` and sets
  `vault_password_file = ./config/.vault-pass`; Ansible does not start without that file
  (the tests and checks give it a throwaway one, `scripts/deepops/unrecorded.py`).
- `scripts/setup.sh` starts `config/` from config.example's inventory, `group_vars/` and
  `host_vars/`, only if `config/` is absent.

> **Golden rule:** edit real values only under `config/`. Keep `config.example/`
> generic (placeholders + commented examples). Anything you put in `config.example/`
> **is committed and pushed to the public fork.**

## Recommended pattern: `config/` as its own private repo + ansible-vault

This is DeepOps' documented recommendation and keeps your real config version-controlled
and backed up while staying invisible to the public fork.

### 1. Create the working config from the template

```bash
cd <deepops>
scripts/setup.sh    # starts config/ from config.example: inventory, group_vars, host_vars
```

### 2. Make `config/` its own private git repo

```bash
cd <deepops>/config
git init -b main
printf '.vault-pass\n*.vault-pass\nvault-password*\n' > .gitignore   # never commit the vault password
git add -A && git commit -m "Initial private cluster config"
gh repo create deepops-config --private --source=. --remote=origin --push
```

The outer DeepOps repo treats `config/` as ignored and never recurses into its `.git`;
the two repos are fully independent.

### 3. Put real data in `config/`

```bash
cd <deepops>/config
vim inventory                      # real hostnames / IPs
vim group_vars/slurm-cluster.yml   # real NFS exports, secrets, slurm_conf, partitions, ...
vim group_vars/all.yml
git add -A && git commit -m "Real prod cluster" && git push
```

The Slurm config (every `slurm.conf` option, the node, partition and gres.conf lines)
is settings in `group_vars` and `host_vars`, rendered by the role and checked against
Slurm's parameter list: [Slurm's config files from settings](../slurm-cluster/slurm-conf.md).

### 4. Secrets via ansible-vault (encrypted values, grep-able names)

```bash
cd <deepops>
( umask 077; head -c 32 /dev/urandom | base64 > config/.vault-pass )   # or your chosen password
chmod 600 config/.vault-pass
```

`ansible.cfg` already reads it from there:

```ini
vault_password_file = ./config/.vault-pass
```

Each secret is vaulted inline with `ansible-vault encrypt_string`, in the same
group_vars file as its plaintext neighbours. Names stay readable and grep-able, and a
diff shows which secret changed. Run it from the DeepOps root so `ansible.cfg` supplies
the password file; `--prompt` reads the value without echo or shell history:

```bash
uv run scripts/deepops/vault_set.py slurm_db_password   # typed twice, never shown
# paste the printed `slurm_db_password: !vault |` block into config/group_vars/<group>.yml
```

A secret a running service already has (a cluster deepops takes over: the accounting
database's password in its `slurmdbd.conf`) is vaulted from that file, never typed or
shown; `--stdin` takes one line from a pipe:

```bash
sudo sed -n 's/^StoragePass=//p' /etc/slurm/slurmdbd.conf \
  | uv run scripts/deepops/vault_set.py slurm_db_password --stdin
```

Read a value back with `uv run scripts/deepops/vault_show.py slurm_db_password`
(`--host <node>` checks that host's host_vars first). `ansible -m debug` cannot do it:
it prints vaulted values as `$REDACTED$` since ansible-core 2.19.

To change the vault password, re-encrypt every value (`ansible-vault rekey` only
handles whole encrypted files).

Commit the ciphertext to the **private** repo; never commit `config/.vault-pass`.

Secrets that are keys rather than chosen values (the MUNGE key, the Slurm repository
signing key pair) are whole files under `config/files/`. Nobody makes them by hand: the
first play of every playbook that deploys Slurm (`playbooks/slurm-cluster/site-secrets.yml`,
`roles/site_secrets`) writes each one that is missing, vaulted with this password file,
and never replaces one. A MUNGE key the hosts already share is adopted, not replaced. So the password file must exist before the first deploy; commit
the files the play reports.

### 5. Run exactly as before

```bash
cd <deepops>
ansible-playbook -l slurm-cluster playbooks/slurm-cluster.yml
```

Inventory and the vault password resolve automatically from `ansible.cfg`.

## Pulling upstream DeepOps updates without clobbering `config/`

`config/` is gitignored, so `git pull` / `rebase` / `checkout` physically cannot touch or
stage it -- only the `config.example/` template changes upstream.

```bash
cd <deepops>
git remote add upstream https://github.com/NVIDIA/deepops.git   # one-time
git fetch upstream --tags
git diff HEAD upstream/master -- config.example/   # spot new/changed template params
git merge upstream/master                          # update your fork
```

Then reconcile any new keys into your private `config/group_vars/*.yml` and commit them in
the **private** repo. Because `config/` and `config.example/` are different directories,
upstream template edits never overwrite your live config.

## Alternatives (and why the above is preferred here)

- **Separate inventory repo** (`-i ../site-config/prod/hosts`): cleanest isolation, but two
  repos to wire together; equivalent in spirit to the `config/` overlay, which DeepOps
  already wires for you.
- **git submodule** for `config/`: pins an exact config commit to a code commit, but adds
  clone/update friction and can leak the private repo URL via `.gitmodules`.
- **SOPS / git-crypt** instead of ansible-vault: fine if you already use them, but
  ansible-vault is built in and needs no extra tooling.
- **git subtree**: vendors full history *into* the repo -- the opposite of keeping config
  out of a public repo; avoid for this use case.
