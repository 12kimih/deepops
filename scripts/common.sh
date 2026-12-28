#!/bin/bash
# Sourced at the top of the shell tools: the repository root, the site configuration
# and its whole-file defaults, the site's env.sh overrides, and a debug line.
# It sets no variable of its caller's own (SCRIPT_DIR stays the caller's).

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd)"
DEEPOPS_CONFIG_DIR="${DEEPOPS_CONFIG_DIR:-${ROOT_DIR}/config}"

# A whole file of the site configuration (helm values, manifests): the site's own when
# it has one, else config.example's, which is the default. config/ holds only what
# differs, so a site file equal to config.example's is a copy (config_lint.py refuses it).
deepops_config_file() {
  if [ -e "${DEEPOPS_CONFIG_DIR}/$1" ]; then
    printf '%s\n' "${DEEPOPS_CONFIG_DIR}/$1"
  else
    printf '%s\n' "${ROOT_DIR}/config.example/$1"
  fi
}

# The value of variable $2 in role $1's defaults: a pin the shell tools share with a role.
role_default() {
  local value
  value="$(sed -n "s/^$2: *\"\{0,1\}\([^\"#]*[^\"# ]\).*/\1/p" "${ROOT_DIR}/roles/$1/defaults/main.yml")"
  [ -n "${value}" ] || { echo "roles/$1/defaults/main.yml sets no $2" >&2; return 1; }
  printf '%s\n' "${value}"
}

# Helm release $1 in namespace $2 of chart $3 from repository $4 at version $5, with the
# values the other arguments give (helm's own --values, --set-string). It is changed only
# where it is missing, failed, at another version, or its values are not these. Done is when
# its pods run: helm --wait lets a DaemonSet miss as many as its maxUnavailable, on a cluster
# of one node all of them.
helm_release_present() {
  local release="$1" namespace="$2" chart="$3" repo="$4" version="$5" before after
  shift 5
  before="$(helm list --namespace "${namespace}" --filter "^${release}\$" --deployed --output json)"
  if [[ "${before}" == *"\"chart\":\"${chart}-${version}\""* ]]; then
    before="$(helm get values "${release}" --namespace "${namespace}" --output json)"
    after="$(helm upgrade "${release}" "${chart}" --repo "${repo}" --version "${version}" --namespace "${namespace}" \
      --reset-values "$@" --dry-run=server --output json | python3 -c 'import json, sys; print(json.dumps(json.load(sys.stdin).get("config")))')"
    if python3 -c 'import json, sys; sys.exit(json.loads(sys.argv[1]) != json.loads(sys.argv[2]))' "${before}" "${after}"; then
      helm_release_runs "${release}" "${namespace}" || return 1
      echo "Helm release ${release} is as it should be (${chart} ${version})."
      return 0
    fi
  fi
  helm upgrade --install "${release}" "${chart}" --repo "${repo}" --version "${version}" \
    --namespace "${namespace}" --create-namespace --reset-values --wait --timeout 20m "$@" || return 1
  helm_release_runs "${release}" "${namespace}"
}

# Wait until every pod of Helm release $1 in namespace $2 runs.
helm_release_runs() {
  local workload
  for workload in $(kubectl get deployment,daemonset,statefulset --namespace "$2" --selector "app.kubernetes.io/instance=$1" --output name); do
    kubectl rollout status --namespace "$2" "${workload}" --timeout 20m || return 1
  done
}

# The site's overrides of the tools' variables, version-controlled with its config.
if [ -f "${DEEPOPS_CONFIG_DIR}/env.sh" ]; then
  # shellcheck source=/dev/null
  source "${DEEPOPS_CONFIG_DIR}/env.sh"
fi

# The DeepOps version for debug output; config/env.sh may set it.
if [ -z "${DEEPOPS_VERSION:-}" ]; then
  DEEPOPS_VERSION="$(git -C "${ROOT_DIR}" describe --tags --always 2>/dev/null || echo unknown)"
fi

echo "Starting '${0}';  DeepOps version '${DEEPOPS_VERSION}'"
