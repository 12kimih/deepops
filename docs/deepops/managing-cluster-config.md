# Managing private cluster config in a public DeepOps fork

If you maintain a **public** DeepOps fork but run a **private** cluster, your
site-specific settings (real inventory/IPs, `NodeName=` hardware lines, NFS exports,
usernames, secrets) must never be committed to the public repo. DeepOps is already
wired for exactly this without any `.gitignore` or `ansible.cfg` changes.

How it works (already in the repo):

- `.gitignore` ignores `/config*/` but keeps `!/config.example/`, so `config/` is
  invisible to git while the `config.example/` **template** is tracked.
- `ansible.cfg` points `inventory = ./config/inventory,...` and sets
  `vault_password_file = ./config/.vault-pass`; Ansible does not start without that file
  (the tests and checks give it a throwaway one, `scripts/deepops/unrecorded.py`).
- `scripts/setup.sh` starts `config/` from config.example's inventory, `group_vars/` and
  `host_vars/`, only if `config/` is absent, with a random vault password
  (`config/.vault-pass`) and a `.gitignore` that keeps it out of the config's own
  repository. Of a `config/` that is there without that password it only says so.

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
cat .gitignore      # setup.sh's: .vault-pass, *.vault-pass, vault-password*; write it where it is missing
git add -A && git commit -m "feat: the cluster's configuration"
gh repo create <cluster>-config --private --source=. --remote=origin --push
```

The outer DeepOps repo treats `config/` as ignored and never recurses into its `.git`;
the two repos are fully independent.

### 3. Put real data in `config/`

```bash
cd <deepops>/config
vim inventory                      # real hostnames / IPs
vim group_vars/slurm-cluster.yml   # real NFS exports, secrets, slurm_conf, partitions, ...
vim group_vars/all.yml
git add -A && git commit -m "feat: the cluster's hosts and settings" && git push
```

The Slurm config (every `slurm.conf` option, the node, partition and gres.conf lines)
is settings in `group_vars` and `host_vars`, rendered by the role and checked against
Slurm's parameter list: [Slurm's config files from settings](../slurm-cluster/slurm-conf.md).

### 4. Secrets via ansible-vault (encrypted values, grep-able names)

The password is `config/.vault-pass`. `setup.sh` made one with the configuration: copy it
into a password manager. On another machine, or for a password of your own before
anything is vaulted, write it by hand:

```bash
cd <deepops>
( umask 077; cat > config/.vault-pass )   # paste it, then Ctrl-D
```

`ansible.cfg` already reads it from there:

```ini
vault_password_file = ./config/.vault-pass
```

Each secret is vaulted inline with `scripts/deepops/vault_set.py`, in the same
group_vars file as its plaintext neighbours. Names stay readable and grep-able, and a
diff shows which secret changed. Run it from the DeepOps root so `ansible.cfg` supplies
the password file; the value never comes on a command line, where the shell keeps it:

```bash
uv run scripts/deepops/vault_set.py slurm_db_password   # typed twice, never shown
# paste the printed `slurm_db_password: !vault |` block into config/group_vars/<group>.yml
```

A value several clusters share (the Slack manager app's token, in one workspace) is
typed once: each `--into` adds it to that file, vaulted with the password of the config
the file is in, and nothing is written unless every file is in a config and sets it
nowhere yet:

```bash
uv run scripts/deepops/vault_set.py slack_manager_token \
  --into config/group_vars/all.yml --into ../other-cluster/config/group_vars/all.yml
```

A secret a running service already has (a cluster deepops takes over: the accounting
database's password in its `slurmdbd.conf`) is vaulted from that file, never typed or
shown; `--stdin` takes one line from a pipe:

```bash
sudo sed -n 's/^StoragePass=//p' /etc/slurm/slurmdbd.conf \
  | uv run scripts/deepops/vault_set.py slurm_db_password --stdin
```

A renewed certificate goes into every config that has it at once, from the files the issuer
sent, before the old one ends. The script finds the certificate the key belongs to, orders
its issuers behind it, refuses a pair a server could not use, and never shows the key:

```bash
uv run scripts/deepops/vault_certificate.py issued.pem issued.key \
  --into config/files/tls/fullchain.pem config/files/tls/privkey.pem \
  --into ../other-cluster/config/files/tls/fullchain.pem ../other-cluster/config/files/tls/privkey.pem
```

Read a value back with `uv run scripts/deepops/vault_show.py slurm_db_password`
(`--host <node>` checks that host's host_vars first). `ansible -m debug` cannot do it:
it prints vaulted values as `$REDACTED$` since ansible-core 2.19.

To change the vault password, re-encrypt every value (`ansible-vault rekey` only
handles whole encrypted files).

Commit the ciphertext to the **private** repo; never commit `config/.vault-pass`.

Secrets that are keys rather than chosen values (the MUNGE key, the Slurm repository
signing key pair) are whole files under `config/files/`. Nobody makes them by hand: the
first plays of every playbook that deploys Slurm (`playbooks/slurm-cluster/site-secrets.yml`,
`roles/site_secrets`) writes each one that is missing, vaulted with this password file,
and never replaces one. A MUNGE key the hosts already share is adopted, not replaced. So the password file must exist before the first deploy; commit
the files the play reports.

### 5. Run exactly as before

```bash
cd <deepops>
ansible-playbook -l slurm-cluster playbooks/slurm-cluster.yml
```

Inventory and the vault password resolve automatically from `ansible.cfg`.

## Updating DeepOps without touching `config/`

`config/` is git-ignored, so no pull, rebase or checkout of DeepOps can change or stage it. `scripts/deepops/sync.py` moves both repositories together; [Updating](update-deepops.md) has the steps and how to find settings that changed.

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
