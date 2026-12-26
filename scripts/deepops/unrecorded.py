"""The environment of an Ansible run that leaves no record and reads no site secret: a
test or a molecule scenario.

    subprocess.run([... "ansible-playbook" ...], env=unrecorded.env(KEY="value"))

ansible.cfg records every run with ARA (callback_plugins = ./plugins/callback), so the
operator's history shows what each run did. A run that is not the operator's points
ANSIBLE_CALLBACK_PLUGINS at an empty directory instead and loads no callback. ansible.cfg
also names the site's vault password file (config/.vault-pass), without which Ansible
does not start; such a run needs no site secret, so it gets a throwaway password of its
own (a test that vaults something passes its own file), and runs where no site config
is (CI, a fresh clone) as where one is. The one
definition: scripts/deepops/molecule.py and every test that starts Ansible use it
(tests/run-record), and scripts/check.sh exports the same for the suites it runs.
Standard library only.
"""

import atexit
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import settled_tree  # noqa: E402

# The repository's Galaxy collections (scripts/deepops/galaxy.py, ansible.cfg collections_path).
COLLECTIONS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "collections"
)

# How long one such run may take: a bound against a hang, not a performance test, so
# sized for a shared, loaded host (a 180 s bound failed at load 50, 2026-11).
TIMEOUT = 1800

_DIR = []


def _scratch():
    """A directory, made once per process and removed at its exit, holding an empty
    callback directory and a throwaway vault password file."""
    if not _DIR:
        top = tempfile.mkdtemp(prefix="deepops-unrecorded-")
        atexit.register(shutil.rmtree, top, True)
        os.mkdir(os.path.join(top, "no-callbacks"))
        with open(os.path.join(top, "vault-pass"), "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(16) + "\n")
        _DIR.append(top)
    return _DIR[0]


def callback_dir():
    """An empty directory: no callback plugin loads from it."""
    return os.path.join(_scratch(), "no-callbacks")


def vault_password_file():
    """A vault password file that decrypts nothing of the site's."""
    return os.path.join(_scratch(), "vault-pass")


def env(base=None, **extra):
    """BASE (os.environ by default) with EXTRA, no callback plugins, a fact
    cache of its own and, unless EXTRA names one, the throwaway vault password file.

    ansible.cfg keeps facts in the operator's ~/.cache/deepops/ansible-facts; a test
    play on localhost wrote its checkout's interpreter there (discovered_interpreter_python
    under /tmp), and once that checkout was gone every later localhost play, tests in
    other checkouts and real runs delegating to localhost, failed: "The module
    interpreter ... was not found" (2026-11-23).

    Under scripts/check.sh (DEEPOPS_RUN_LOCKS and DEEPOPS_SHARED_LOCKS in its scratch),
    each environment gets lock directories of its own inside those: plays of tests side
    by side against the same inventory (localhost,) never hold each other's lock."""
    source = os.environ if base is None else base
    inventory = extra.get("ANSIBLE_INVENTORY", "x")
    if not all(part.strip() for part in inventory.split(",")):
        raise ValueError(
            f"ANSIBLE_INVENTORY={inventory!r} is a list of paths: its empty name is the current directory,"
            " whose programs Ansible would run; give -i 'localhost,' or an inventory file"
        )
    locks = {
        name: tempfile.mkdtemp(prefix="run-", dir=source[name])
        for name in ("DEEPOPS_RUN_LOCKS", "DEEPOPS_SHARED_LOCKS")
        if source.get(name) and os.path.isdir(source[name])
    }
    return {
        **source,
        # A test's play changes nothing in the checkout it runs from: its ansible-playbook
        # asks once about each path there.
        "PATH": settled_tree.path(source.get("PATH", os.defpath)),
        "ANSIBLE_VAULT_PASSWORD_FILE": vault_password_file(),
        # ansible.cfg's collections_path is relative (./collections): from a play's own
        # directory (a test's temporary one) Ansible would not find the collections
        # galaxy.py installs, and a redirect into one (ansible.builtin.json to
        # ansible.posix.json) fails to load.
        "ANSIBLE_COLLECTIONS_PATH": COLLECTIONS,
        **locks,
        **extra,
        "ANSIBLE_CALLBACK_PLUGINS": callback_dir(),
        "ANSIBLE_CACHE_PLUGIN_CONNECTION": tempfile.mkdtemp(prefix="facts-", dir=_scratch()),
    }
