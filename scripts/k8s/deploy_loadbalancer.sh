#!/usr/bin/env bash
# The cluster's load balancer: MetalLB on layer 2, by its Helm chart, with the site's address
# pool (config/helm/metallb-resources.yml). A second run changes nothing; an installation at
# another chart version is taken to the pinned one and keeps its pools.
#   HELM_METALLB_CHART_VERSION    another chart version than the pin
#   HELM_CHARTS_REPO_METALLB      the chart repository (a mirror, in an airgap)
#   METALLB_SPEAKER_REPO, METALLB_CONTROLLER_REPO   the images' repositories (mirrors)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
ROOT_DIR="${SCRIPT_DIR}/../.."
# shellcheck source=scripts/common.sh
source "${ROOT_DIR}/scripts/common.sh"

namespace=deepops-loadbalancer
chart_version="${HELM_METALLB_CHART_VERSION:-$(role_default deploy_defaults k8s_metallb_chart_version)}"

"${SCRIPT_DIR}/install_helm.sh"
kubectl version >/dev/null || { echo "Unable to talk to the Kubernetes API" >&2; exit 1; }

# The site's values lie over ours: a file of an earlier release says nothing of what a newer
# chart has to be told (its BGP daemons, the nodes it leaves out).
arguments=(--values "${ROOT_DIR}/config.example/helm/metallb.yml")
if [ -e "${DEEPOPS_CONFIG_DIR}/helm/metallb.yml" ]; then
    arguments+=(--values "${DEEPOPS_CONFIG_DIR}/helm/metallb.yml")
fi
if [ -n "${METALLB_SPEAKER_REPO:-}" ]; then
    arguments+=(--set-string "speaker.image.repository=${METALLB_SPEAKER_REPO}")
fi
if [ -n "${METALLB_CONTROLLER_REPO:-}" ]; then
    arguments+=(--set-string "controller.image.repository=${METALLB_CONTROLLER_REPO}")
fi

# AddressPool, the kind before IPAddressPool, is gone since 0.14.2, its CRD too: an upgrade
# would take the pools of that kind, and with them the addresses of the services.
legacy="$(kubectl get crd addresspools.metallb.io --ignore-not-found --output name)"
if [ -n "${legacy}" ] && [ -n "$(kubectl get addresspools.metallb.io --all-namespaces --output name)" ]; then
    echo "This cluster has AddressPool objects, which MetalLB ${chart_version} does not know. Make each an" >&2
    echo "IPAddressPool with an L2Advertisement (config.example/helm/metallb-resources.yml), delete the old" >&2
    echo "ones, and run this script again. Nothing was changed." >&2
    exit 1
fi

# "If you're using kube-proxy in IPVS mode ... you have to enable strict ARP mode"
# (Installation, Preparation): without it every node answers for the address.
proxy="$(kubectl get configmap kube-proxy --namespace kube-system --ignore-not-found --output 'jsonpath={.data.config\.conf}')"
if grep -Eq '^mode: "?ipvs' <<<"${proxy}" && grep -Eq 'strictARP: false' <<<"${proxy}"; then
    {
        echo "kube-proxy runs in IPVS mode without strict ARP, and MetalLB needs it: every node would answer for"
        echo "the address. Nothing was changed."
        echo "  1. Set kube_proxy_strict_arp: true in config/group_vars/k8s_cluster.yml (config.example has it), which"
        echo "     playbooks/k8s-cluster.yml gives a cluster it makes."
        echo "  2. On this cluster, which runs already, change kube-proxy's own configuration too:"
        echo "       kubectl get configmap kube-proxy -n kube-system -o yaml | sed 's/strictARP: false/strictARP: true/' | kubectl apply -f -"
        echo "       kubectl rollout restart -n kube-system daemonset/kube-proxy"
        echo "  3. Run this script again."
    } >&2
    exit 1
fi

# The speaker needs elevated permissions: "the namespace MetalLB is deployed to must be
# labelled" (Installation, Installation with Helm).
if ! kubectl get namespace "${namespace}" >/dev/null 2>&1; then
    kubectl create namespace "${namespace}"
fi
for level in enforce audit warn; do
    kubectl label namespace "${namespace}" --overwrite "pod-security.kubernetes.io/${level}=privileged" >/dev/null
done

helm_release_present metallb "${namespace}" metallb \
    "${HELM_CHARTS_REPO_METALLB:-https://metallb.github.io/metallb}" "${chart_version}" "${arguments[@]}"

# Only where there is no pool yet: one the site has changed since is its own.
if [ -z "$(kubectl get ipaddresspools.metallb.io --namespace "${namespace}" --output name)" ]; then
    kubectl apply --namespace "${namespace}" --filename "$(deepops_config_file helm/metallb-resources.yml)"
fi
