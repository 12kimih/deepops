#!/usr/bin/env bash
# The cluster's Ingress controller: HAProxy's, by its Helm chart, serving the class "haproxy"
# on ports 80 and 443 of the control-plane nodes. A second run changes nothing.
#   HELM_INGRESS_CONFIG           the chart's values (default: workloads/examples/k8s/
#                                 ingress-loadbalancer.yml where MetalLB is installed, else
#                                 ingress-nodeport.yml)
#   HELM_INGRESS_CHART_VERSION    another chart version than the pin
#   HELM_CHARTS_REPO_INGRESS      the chart repository (a mirror, in an airgap)
#   HAPROXY_INGRESS_IMAGE         the controller's image repository (a mirror)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
ROOT_DIR="${SCRIPT_DIR}/../.."
# shellcheck source=scripts/common.sh
source "${ROOT_DIR}/scripts/common.sh"

namespace=deepops-ingress release=haproxy-ingress
# One pin for this and the Run:ai platform (roles/runai).
chart_version="${HELM_INGRESS_CHART_VERSION:-$(role_default runai runai_platform_ingress_chart_version)}"
chart_repo="${HELM_CHARTS_REPO_INGRESS:-$(role_default runai runai_platform_ingress_repo)}"

"${SCRIPT_DIR}/install_helm.sh"
kubectl version >/dev/null || { echo "Unable to talk to the Kubernetes API" >&2; exit 1; }

# Ingress NGINX is retired: no release and no security fix since March 2026. Both controllers
# would take ports 80 and 443 of the same nodes, and Ingress objects name their class.
old="$(helm list --all-namespaces --all --output json | python3 -c '
import json, sys
for r in json.load(sys.stdin):
    if r["chart"].startswith("ingress-nginx-"):
        print(r["name"], "--namespace", r["namespace"])')"
if [ -n "${old}" ]; then
    {
        echo "This cluster runs Ingress NGINX, which is retired and gets no security fixes. HAProxy's"
        echo "controller takes its place and its ports, so it is not installed beside it. Nothing was changed."
        echo "  1. Give the Ingress objects that name the class nginx the class haproxy:"
        echo "       kubectl get ingress --all-namespaces"
        echo "  2. Remove the old controller; until step 3 no Ingress of the cluster answers:"
        while read -r line; do echo "       helm uninstall ${line}"; done <<<"${old}"
        echo "  3. Run this script again."
    } >&2
    exit 1
fi

if [ -z "${HELM_INGRESS_CONFIG:-}" ]; then
    HELM_INGRESS_CONFIG="${ROOT_DIR}/workloads/examples/k8s/ingress-nodeport.yml"
    if [ -n "$(helm list --namespace deepops-loadbalancer --filter '^metallb$' --short)" ]; then
        HELM_INGRESS_CONFIG="${ROOT_DIR}/workloads/examples/k8s/ingress-loadbalancer.yml"
    fi
fi

arguments=(--values "${HELM_INGRESS_CONFIG}")
if [ -n "${HAPROXY_INGRESS_IMAGE:-}" ]; then
    arguments+=(--set-string "controller.image.repository=${HAPROXY_INGRESS_IMAGE}")
fi
helm_release_present "${release}" "${namespace}" kubernetes-ingress "${chart_repo}" "${chart_version}" "${arguments[@]}"
