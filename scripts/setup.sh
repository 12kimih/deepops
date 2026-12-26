#!/usr/bin/env bash

# DeepOps setup/bootstrap script
#   This script installs required dependencies on a system so it can run Ansible
#   and initializes the DeepOps directory. Run it from a clone of the repository.

# Determine current directory and root directory
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
ROOT_DIR="${SCRIPT_DIR}/.."

# Configuration (Python and tool versions live in pyproject.toml / uv.lock, collections
# and Galaxy roles in roles/requirements.yml)
# The site config directory; every tool reads DEEPOPS_CONFIG_DIR (scripts/common.sh too).
CONFIG_DIR="${DEEPOPS_CONFIG_DIR:-${ROOT_DIR}/config}"
KUBESPRAY_PYTHON="${KUBESPRAY_PYTHON:-3.13}"    # Newest Python the pinned Kubespray supports

###

# Set distro-specific variables
# shellcheck source=/dev/null
. /etc/os-release
DEPS_DEB=(git curl sshpass wget)
DEPS_EL=(git curl python3-libselinux sshpass wget)

# Disable interactive prompts from Apt
export DEBIAN_FRONTEND=noninteractive

# Exit if run as root
if [ "$(id -u)" -eq 0 ] ; then
    echo "Please run as a regular user" >&2
    exit 1
fi

# Run a command as root, with the proxy of the shell that runs this (docs/deepops/
# proxy-k8s-cluster.md), which sudo drops from the environment.
PROXY=()
for name in http_proxy https_proxy no_proxy ; do
    if [ -n "${!name:-}" ] ; then PROXY+=("${name}=${!name}") ; fi
done
as_sudo() {
    if [ "${#PROXY[@]}" -gt 0 ] ; then sudo -H env "${PROXY[@]}" "$@" ; else sudo "$@" ; fi
}

# Every package transaction of deepops carries its mark (roles/deepops_paths
# deepops_package_mark), so apt's and dnf's history tell it from a person's
# (roles/host_drift: the checks' lua5.4 read as a hand install on the head node,
# 2026-12-09): apt-get as an option, dnf as the transaction's comment.
PACKAGE_MARK="$(sed -n 's/^deepops_package_mark: "\(.*\)"$/\1/p' roles/deepops_paths/defaults/main.yml)"
: "${PACKAGE_MARK:?roles/deepops_paths/defaults/main.yml names no deepops_package_mark}"
APT_RUN=(apt-get -o "${PACKAGE_MARK}=setup.sh")
DNF_RUN=(dnf "--comment=${PACKAGE_MARK}=setup.sh")

# Install software dependencies
# The provisioning machine runs one of the platforms deepops deploys to
# (docs/deepops/platforms.md) or anything else with these installed by hand.
case "$ID" in
    rocky)
        # sshpass is in EPEL, which on Rocky Linux comes from its own extras repository
        # with CodeReady Builder enabled first (docs.fedoraproject.org/en-US/epel/).
        as_sudo "${DNF_RUN[@]}" -y -q install dnf-plugins-core
        as_sudo dnf config-manager --set-enabled crb
        as_sudo "${DNF_RUN[@]}" -y -q install epel-release
        as_sudo "${DNF_RUN[@]}" -y -q install "${DEPS_EL[@]}"
        ;;
    ubuntu)
        as_sudo "${APT_RUN[@]}" -q update
        as_sudo "${APT_RUN[@]}" -yq install "${DEPS_DEB[@]}"
        ;;
    *)
        # Not an error: this branch is an escape hatch. Everything after this
        # case is distro-agnostic, so the run continues and the hard gate on
        # uv bootstrap below reports a genuine missing dependency. Keeping it
        # non-fatal is what lets AlmaLinux, Debian and friends work.
        echo "WARNING: no automatic dependency install for OS '${ID}' (ID_LIKE='${ID_LIKE:-none}')" >&2
        echo "If setup fails below, install these manually and re-run:" >&2
        echo "  RPM-based: ${DEPS_EL[*]}" >&2
        echo "  DEB-based: ${DEPS_DEB[*]}" >&2
        ;;
esac

# Install the locked Python environment
REPO_DIR="$(cd "${ROOT_DIR}" && pwd)"
# uv provides the Python interpreter and the locked environment (.venv); its own
# version is the one pyproject.toml requires.
export PATH="${HOME}/.local/bin:${PATH}"
UV_VERSION="$(sed -n 's/^required-version = "==\(.*\)"/\1/p' "${REPO_DIR}/pyproject.toml" 2>/dev/null)"
if ! command -v uv >/dev/null 2>&1 || { [ -n "${UV_VERSION}" ] && [ "$(uv --version | awk '{print $2}')" != "${UV_VERSION}" ]; } ; then
    # shellcheck disable=SC2016  # $0 is the URL, expanded by the inner shell
    bash -c 'set -o pipefail; curl -LsSf "$0" | sh' "https://astral.sh/uv/${UV_VERSION:+${UV_VERSION}/}install.sh"
fi
command -v uv >/dev/null 2>&1 || { echo "ERROR: Unable to install uv" >&2; exit 1; }
cd "${REPO_DIR}" || exit 1
uv sync --locked || { echo "ERROR: uv sync failed" >&2; exit 1; }
# Every Ansible run is recorded with ARA through plugins/callback (ansible.cfg). Earlier
# versions linked .callback_plugins to the ARA package's callback directory: that link
# goes, and nothing else by that name.
case "$(readlink .callback_plugins 2>/dev/null)" in
    */ara/plugins/callback) rm -f .callback_plugins ;;
esac
# The tools scripts/check.sh runs from outside .venv, the missing ones (CI does the same).
# --missing-tools names them for this machine's family.
mapfile -t CHECK_TOOLS < <(scripts/check.sh --missing-tools)
if [ "${#CHECK_TOOLS[@]}" -gt 0 ] ; then
    case "$ID" in
        ubuntu*|debian*) as_sudo "${APT_RUN[@]}" -yq install --no-install-recommends "${CHECK_TOOLS[@]}" ;;
        rocky) as_sudo "${DNF_RUN[@]}" -y -q install "${CHECK_TOOLS[@]}" ;;
        *) echo "NOTE: scripts/check.sh also needs: ${CHECK_TOOLS[*]}" >&2 ;;
    esac
fi
# deepops's git hooks, linked from the main worktree (scripts/deepops/install-hooks.sh).
scripts/deepops/install-hooks.sh

# Start the site configuration with what Ansible reads from the inventory directory
# alone: the inventory and its variables (config.example's settings, to edit). Every
# other file of config.example is the default the tools read while the site has none
# (scripts/common.sh deepops_config_file), so a copy would only hide its updates; a
# site adds a file there to change it. config_lint.py's INVENTORY_DIR names the same.
if grep -i deepops README.md >/dev/null 2>&1 ; then
    if [ ! -d "${CONFIG_DIR}" ] ; then
        mkdir -p "${CONFIG_DIR}"
        for part in inventory group_vars host_vars ; do
            cp -Rp "${ROOT_DIR}/config.example/${part}" "${CONFIG_DIR}/"
        done
        echo "Created ${CONFIG_DIR} from config.example (inventory, group_vars, host_vars)"
        # Ansible starts nothing without the password file ansible.cfg names. A config made
        # here holds nothing vaulted yet, so any password does, and the config's own git
        # never takes it (docs/deepops/managing-cluster-config.md).
        printf '%s\n' .vault-pass '*.vault-pass' 'vault-password*' > "${CONFIG_DIR}/.gitignore"
        (umask 077 && head -c 32 /dev/urandom | base64 > "${CONFIG_DIR}/.vault-pass")
        echo "Created ${CONFIG_DIR}/.vault-pass, which its secrets will be vaulted with: keep a copy in a password manager"
    else
        echo "Configuration directory '${CONFIG_DIR}' exists, not overwriting"
        # Never made here: its secrets are vaulted with a password someone holds.
        if [ ! -e "${CONFIG_DIR}/.vault-pass" ] ; then
            echo "WARNING: ${CONFIG_DIR}/.vault-pass is missing, and Ansible does not start without it: put the password this configuration's secrets are vaulted with there (chmod 600)" >&2
        fi
    fi
fi

# The site config, when it is a git repository, checks its own commits with the same
# settings checks (scripts/deepops/config-pre-commit.sh) and messages.
if [ -d "${CONFIG_DIR}/.git" ] ; then
    scripts/deepops/install-hooks.sh --config "${CONFIG_DIR}"
fi

# Install the Galaxy collections and roles (roles/requirements.yml, then config/requirements.yml)
echo "Installing Ansible Galaxy collections and roles..."
DEEPOPS_CONFIG_DIR="${CONFIG_DIR}" uv run scripts/deepops/galaxy.py >/dev/null || { echo "ERROR: Galaxy install failed" >&2; exit 1; }

# Update submodules
if command -v git &> /dev/null ; then
    git submodule update --init
else
    echo "ERROR: Unable to update Git submodules, 'git' command not found"
fi

# Kubespray pins its own Ansible, so the Kubernetes playbooks run from a separate
# environment, rebuilt from the submodule's requirements.txt on every run.
if [ -f submodules/kubespray/requirements.txt ] ; then
    uv venv -q --clear --python "${KUBESPRAY_PYTHON}" .venv-kubespray
    uv pip install -q --python .venv-kubespray -r submodules/kubespray/requirements.txt
    # The same ARA as .venv (uv.lock), so the shared callback loads there too.
    uv pip install -q --python .venv-kubespray "ara[server]==$(uv run --locked python -c 'import importlib.metadata as m; print(m.version("ara"))')"
    # Kubespray reads facts by their old names (ansible_default_ipv4), which ansible.cfg
    # leaves out; playbooks/k8s-cluster.yml stops without this.
    echo 'export ANSIBLE_INJECT_FACT_VARS=true' >> .venv-kubespray/bin/activate
fi

# Earlier versions activated /opt/deepops/env from ~/.bashrc; uv run replaces that. Only
# a file that has the line is edited, and no backup copy is left beside it.
if grep -qx 'source /opt/deepops/env/bin/activate' "${HOME}/.bashrc" 2>/dev/null ; then
    sed -i '\|^source /opt/deepops/env/bin/activate$|d' "${HOME}/.bashrc"
fi

echo
echo "*** Setup complete ***"
echo "Run Ansible through uv, which keeps .venv equal to uv.lock:  uv run ansible-playbook ..."
echo "For the Kubernetes playbooks:  source .venv-kubespray/bin/activate"
# Once per machine: the run history's server (roles/ara_server), a unit up after every
# boot, and the deploy locks every administrator shares (roles/deploy_lock); without
# them runs record offline, slower, and see only this account's runs, and say so.
echo "Once (the run history's server, up across reboots, and the shared deploy locks):"
echo "  uv run ansible-playbook -K playbooks/utilities/ara-server.yml"
echo
