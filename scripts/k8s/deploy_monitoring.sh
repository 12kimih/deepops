#!/usr/bin/env bash

# For additional information on the GPU Monitoring tools see:
# https://github.com/NVIDIA/dcgm-exporter
# https://ngc.nvidia.com/catalog/helm-charts/nvidia:gpu-operator
# https://ngc.nvidia.com/catalog/containers/nvidia:k8s:dcgm-exporter
# https://github.com/prometheus-community/helm-charts

# Ensure we start in the correct working directory
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
ROOT_DIR="${SCRIPT_DIR}/../.."
cd "${ROOT_DIR}" || exit 1

# Source common libraries and env variables
source ${ROOT_DIR}/scripts/common.sh


HELM_CHARTS_REPO_PROMETHEUS="${HELM_CHARTS_REPO_PROMETHEUS:-https://prometheus-community.github.io/helm-charts}"
HELM_PROMETHEUS_CHART_VERSION="${HELM_PROMETHEUS_CHART_VERSION:-$(role_default deploy_defaults k8s_monitoring_chart_version)}"

PROMETHEUS_YAML_CONFIG="${PROMETHEUS_YAML_CONFIG:-$(deepops_config_file helm/monitoring.yml)}"
PROMETHEUS_YAML_NO_PERSIST_CONFIG="${PROMETHEUS_YAML_NO_PERSIST_CONFIG:-$(deepops_config_file helm/monitoring-no-persist.yml)}"
# The exporter, its image and its counters are the Slurm stack's (roles/nvidia-dcgm-exporter):
# one pin and one counters file for both, so the GPU dashboard reads the same metrics.
DCGM_EXPORTER_DEFAULTS="${ROOT_DIR}/roles/nvidia-dcgm-exporter/defaults/main.yml"
DCGM_CONFIG_CSV="${DCGM_CONFIG_CSV:-${ROOT_DIR}/roles/nvidia-dcgm-exporter/files/dcgm-custom-metrics.csv}"
DCGM_EXPORTER_IMAGE="${DCGM_EXPORTER_IMAGE:-$(sed -n 's/^dcgm_exporter_container: *"\(.*\)"$/\1/p' "${DCGM_EXPORTER_DEFAULTS}")}"

function help_me() {
    echo "This script installs the DCGM exporter, Prometheus, Grafana, and configures a GPU Grafana dashboard."
    echo "Grafana's password is the site's (grafana.adminPassword in config/helm/monitoring.yml), else one the chart makes; -p prints it."
    echo ""
    echo "Usage:"
    echo "-h      This message."
    echo "-p      Print monitoring URLs."
    echo "-d      Delete monitoring namespace and crds. Note, this may delete PVs storing prometheus metrics."
    echo "-i      Serve the pages by host name too: installs the Ingress controller (deploy_ingress.sh)."
    echo "-x      Disable persistent data, this deploys Prometheus with no PV backing resulting in a loss of data across reboots."
    echo "-w      Wait and poll the grafana/prometheus/alertmanager URLs until they properly return."
}

function get_opts() {
    while getopts "hdipxw" option; do
        case $option in
            d)
                delete_monitoring
                exit 0
                ;;
            p)
                print_monitoring
                exit 0
                ;;
            h)
                help_me
                exit 1
                ;;
            i)
                MONITORING_INGRESS="true"
                ;;
            x)
		PROMETHEUS_YAML_CONFIG="${PROMETHEUS_YAML_NO_PERSIST_CONFIG}"
		PROMETHEUS_NO_PERSIST="true"
                ;;
            w)
                poll_monitoring_url
                exit 0
                ;;
            * )
                help_me
                exit 1
                ;;
        esac
    done
}

function delete_monitoring() {
    helm uninstall prometheus-operator
    helm uninstall kube-prometheus-stack -n monitoring
    kubectl delete crd prometheuses.monitoring.coreos.com
    kubectl delete crd prometheusrules.monitoring.coreos.com
    kubectl delete crd servicemonitors.monitoring.coreos.com
    kubectl delete crd podmonitors.monitoring.coreos.com
    kubectl delete crd alertmanagers.monitoring.coreos.com
    kubectl delete crd thanosrulers.monitoring.coreos.com
    kubectl delete crd alertmanagerconfigs.monitoring.coreos.com
    kubectl delete crd probes.monitoring.coreos.com
    kubectl delete crd prometheusagents.monitoring.coreos.com
    kubectl delete crd scrapeconfigs.monitoring.coreos.com
    kubectl delete ns monitoring
}

# Chart 92.14.0 uses registry/repository/tag/sha image objects for all
# five components. Keep omitted suffixes from the chart/site values.
function add_monitoring_image_override() {
    local key="$1" reference="$2" image digest="" tag="" registry repository
    [ -z "${reference}" ] && return 0
    if [[ ! "${reference}" =~ ^[a-zA-Z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+(:[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?(@sha256:[a-fA-F0-9]{64})?$ ]]; then
        echo "ERROR: Invalid ${key} mirror; use registry/path[:tag][@sha256:digest]" >&2
        return 1
    fi
    image="${reference%%@*}"
    if [[ "${reference}" == *@* ]]; then
        digest="${reference##*@sha256:}"
    fi
    registry="${image%%/*}"
    repository="${image#*/}"
    if [[ "${repository}" == *:* ]]; then
        tag="${repository##*:}"
        repository="${repository%:*}"
    fi
    if [[ "${repository}" == */ || "${repository}" == *//* ]]; then
        echo "ERROR: Invalid ${key} mirror repository path" >&2
        return 1
    fi
    helm_monitoring_image_args+=(--set-string "${key}.registry=${registry}"
                                --set-string "${key}.repository=${repository}")
    [ -z "${tag}" ] || helm_monitoring_image_args+=(--set-string "${key}.tag=${tag}")
    [ -z "${digest}" ] || helm_monitoring_image_args+=(--set-string "${key}.sha=${digest}")
    return 0
}

# helm COMMAND of the pinned chart with the site's values, and what else is given.
function monitoring_chart() {
    helm "$1" kube-prometheus-stack prometheus-community/kube-prometheus-stack \
        --version "${HELM_PROMETHEUS_CHART_VERSION}" --namespace monitoring --values "${PROMETHEUS_YAML_CONFIG}" "${@:2}"
}

# The example values had this password until 2026-12, and a site's file may be a copy.
function refuse_published_password() {
    if grep -Eq "^  adminPassword: *[\"']?deepops[\"']? *(#.*)?$" "${PROMETHEUS_YAML_CONFIG}"; then
        echo "ERROR: ${PROMETHEUS_YAML_CONFIG} gives Grafana's administrator the password DeepOps published:" >&2
        echo "anyone who reaches port 30200 of a node could sign in with it. Set grafana.adminPassword to one" >&2
        echo "of your own, or take the line out: the chart then makes one, which -p prints." >&2
        exit 1
    fi
}

function setup_prom_monitoring() {
    # Add Helm prometheus-community repo if it doesn't exist
    if ! helm repo list | grep prometheus-community >/dev/null 2>&1 ; then
        helm repo add prometheus-community "${HELM_CHARTS_REPO_PROMETHEUS}"
    fi

    # Configure component mirrors without shell word splitting.
    local -a helm_monitoring_image_args=()
    add_monitoring_image_override prometheusOperator.image "${PROMETHEUS_OPER_REPO}" || exit 1
    add_monitoring_image_override alertmanager.alertmanagerSpec.image "${ALERTMANAGER_REPO}" || exit 1
    add_monitoring_image_override prometheus.prometheusSpec.image "${PROMETHEUS_REPO}" || exit 1
    add_monitoring_image_override grafana.image "${GRAFANA_REPO}" || exit 1
    add_monitoring_image_override grafana.sidecar.image "${GRAFANA_WATCHER_REPO}" || exit 1

    # --all includes failed/pending/uninstalled releases. Lookup errors must not
    # be mistaken for absence. Healthy releases still skip; all other existing
    # releases require the reviewed manual exact-package CRD-first procedure.
    local releases release_status
    if ! releases=$(helm list -n monitoring --all --filter '^kube-prometheus-stack$' -q); then
        echo "ERROR: Cannot determine whether the monitoring release exists" >&2
        exit 1
    fi
    if [ -n "${releases}" ]; then
        if ! release_status=$(helm status -n monitoring kube-prometheus-stack -o json); then
            echo "ERROR: Cannot determine the existing monitoring release state" >&2
            exit 1
        fi
        if ! echo "${release_status}" | grep -Eq '"status": *"deployed"'; then
            echo "ERROR: Existing monitoring release requires manual CRD-first recovery before any workload upgrade." >&2
            echo "Follow docs/k8s-cluster/monitoring-upgrade-92.md using the exact requested chart ${HELM_PROMETHEUS_CHART_VERSION}; do not delete CRDs." >&2
            exit 1
        fi
    fi

    # The way in by host name, where it is asked for (-i) or the site's values make an
    # Ingress, which nothing answers without a controller.
    local component host
    local -a helm_monitoring_ingress_args=()
    if [ -n "${MONITORING_INGRESS}" ] || monitoring_chart template | grep -q '^kind: Ingress$'; then
        ./scripts/k8s/deploy_ingress.sh || exit 1
    fi
    get_ips
    if [ -n "${MONITORING_INGRESS}" ]; then
        for component in alertmanager prometheus grafana; do
            host="${component}-${ingress_ip_string}"
            helm_monitoring_ingress_args+=(--set "${component}.ingress.enabled=true"
                                           --set "${component}.ingress.ingressClassName=haproxy"
                                           --set "${component}.ingress.hosts[0]=${host}")
        done
    fi

    # Deploy Monitoring stack via Prometheus Operator Helm chart
    echo
    echo "Deploying monitoring stack..."
    if ! kubectl get ns monitoring >/dev/null 2>&1 ; then
        kubectl create ns monitoring
    fi
    # Only install missing releases. Plain install also fails safely if another
    # process creates the release after our lookup; never race into an upgrade.
    if [ -z "${releases}" ]; then
        if ! monitoring_chart install --wait --timeout 1200s \
            "${helm_monitoring_ingress_args[@]}" "${helm_monitoring_image_args[@]}" ; then
            echo "ERROR: helm install of kube-prometheus-stack failed" >&2
            exit 1
        fi
    fi
    # Never report success while the release is not deployed
    if ! helm status -n monitoring kube-prometheus-stack -o json 2>/dev/null | grep -Eq '"status": *"deployed"' ; then
        echo "ERROR: Helm release kube-prometheus-stack in namespace monitoring is not in 'deployed' state" >&2
        echo "Inspect with: helm status -n monitoring kube-prometheus-stack" >&2
        exit 1
    fi
    # Prometheus and Alertmanager are made by the chart's operator, which Helm does not wait for.
    if ! kubectl wait prometheus,alertmanager --all -n monitoring --for=condition=Available --timeout=1200s ; then
        echo "ERROR: Prometheus or Alertmanager did not start; see: kubectl get pods -n monitoring" >&2
        exit 1
    fi
}

function setup_gpu_monitoring_dashboard() {
    # Create GPU Dashboard config map
    if ! kubectl -n monitoring get configmap kube-prometheus-grafana-gpu >/dev/null 2>&1 ; then
        kubectl create configmap kube-prometheus-grafana-gpu --from-file=${ROOT_DIR}/src/dashboards/gpu-nodes.json -n monitoring
        kubectl -n monitoring label configmap kube-prometheus-grafana-gpu grafana_dashboard=1
    fi
}

function setup_gpu_monitoring() {
    # Create DCGM metrics config map
    if ! kubectl -n monitoring get configmap dcgm-custom-metrics >/dev/null 2>&1 ; then
        kubectl create configmap dcgm-custom-metrics --from-file=${DCGM_CONFIG_CSV} -n monitoring
    fi

    # Label GPU nodes
    for node in $(kubectl get node --no-headers -o custom-columns=NAME:.metadata.name,GPU:.status.allocatable.nvidia\\.com\\/gpu | grep -v none | awk '{print $1}') ; do
        kubectl label nodes ${node} hardware-type=NVIDIAGPU --overwrite >/dev/null
    done

    # Deploy DCGM node exporter
    if kubectl -n monitoring get pod -l app=dcgm-exporter 2>&1 | grep "No resources found." >/dev/null 2>&1 ; then
        image="${DCGM_EXPORTER_IMAGE}"
        if [ "${DCGM_DOCKER_REGISTRY}" ]; then
            image="${DCGM_DOCKER_REGISTRY}/${image#*/}"
        fi
        sed "s|image: DCGM_EXPORTER_IMAGE|image: \"${image}\"|" "${ROOT_DIR}/workloads/services/k8s/dcgm-exporter.yml" \
            | kubectl create -f -
    fi
    if ! kubectl rollout status daemonset/dcgm-exporter -n monitoring --timeout=1200s ; then
        echo "ERROR: The DCGM exporter does not run on every GPU node; see: kubectl get pods -n monitoring -o wide" >&2
        exit 1
    fi
}

function get_ips(){
    # The first control-plane node; for host names the Ingress controller's own address,
    # where a load balancer gave it one.
    local lb_ip
    master_ip=$(kubectl get nodes -l node-role.kubernetes.io/control-plane= --no-headers -o custom-columns=IP:.status.addresses.*.address | cut -f1 -d, | head -1)
    lb_ip="$(kubectl -n deepops-ingress get service -l app.kubernetes.io/instance=haproxy-ingress -o 'jsonpath={.items[*].status.loadBalancer.ingress[0].ip}' 2>/dev/null)"
    ingress_ip_string="$(echo "${lb_ip:-${master_ip}}" | tr '.' '-').nip.io"
}

function print_monitoring() {
    get_ips

    # Get Grafana auth details
    grafana_user=$(kubectl -n monitoring get secrets kube-prometheus-stack-grafana -o 'go-template={{ index .data "admin-user" }}' | base64 -d)
    grafana_password=$(kubectl -n monitoring get secrets kube-prometheus-stack-grafana -o 'go-template={{ index .data "admin-password" }}' | base64 -d)

    # The host names where there are any, else the node ports
    if [ -z "$(kubectl -n monitoring get ingress -o name 2>/dev/null)" ]; then
        grafana_port=$(kubectl -n monitoring get svc kube-prometheus-stack-grafana --no-headers -o custom-columns=PORT:.spec.ports.*.nodePort)
        prometheus_port=$(kubectl -n monitoring get svc kube-prometheus-stack-prometheus --no-headers -o custom-columns=PORT:.spec.ports.*.nodePort)
        alertmanager_port=$(kubectl -n monitoring get svc kube-prometheus-stack-alertmanager --no-headers -o custom-columns=PORT:.spec.ports.*.nodePort)

        export grafana_url="http://${master_ip}:${grafana_port}/"
        export prometheus_url="http://${master_ip}:${prometheus_port}/"
        export alertmanager_url="http://${master_ip}:${alertmanager_port}/"
    else
        export grafana_url="http://grafana-${ingress_ip_string}/"
        export prometheus_url="http://prometheus-${ingress_ip_string}/"
        export alertmanager_url="http://alertmanager-${ingress_ip_string}/"
    fi

    echo
    echo "Grafana: ${grafana_url}     admin user: ${grafana_user}     admin password: ${grafana_password}"
    echo "Prometheus: ${prometheus_url}"
    echo "Alertmanager: ${alertmanager_url}"
}


function install_dependencies() {
    # kubectl/K8s
    kubectl version
    if [ $? -ne 0 ] ; then
        echo "Unable to talk to Kubernetes API"
        exit 1
    fi

    # Install/initialize Helm if needed
    ./scripts/k8s/install_helm.sh
    # StorageClass (for volumes and MySQL DB)
    kubectl get storageclass 2>&1 | grep "(default)" >/dev/null 2>&1
    if [ $? -ne 0 ] ; then
        echo "No storageclass found"
	echo "This is required to persist Prometheus data"
	echo ""
	if [ "${PROMETHEUS_NO_PERSIST}" ]; then
	    echo "WARNING: Persistence has been disabled, rebooting or migrating the Prometheus Pod will result in loss of all data"
	    sleep 5 # Sleep to give the user time to see a warning
	else
            echo "To continue without persistent storage, run '${0} -x'"
            echo "To setup the nfs-client-provisioner (preferred), run: ansible-playbook playbooks/k8s-cluster/nfs-client-provisioner.yml"
            echo "Or set a StorageClass of the site's own as the default (docs/k8s-cluster/README.md)."
            exit 1
	fi
    fi
}


function poll_monitoring_url() {
    print_monitoring

    # Bounded: a service that never comes up must end in an error, not in a poll that
    # runs for ever, and a stalled request must not hang it either.
    local limit=${MONITORING_POLL_TIMEOUT:-600}
    local deadline=$((SECONDS + limit))
    while ((SECONDS < deadline)); do
        curl -s --max-time 10 --raw -L "${prometheus_url}"     | grep Prometheus && \
        curl -s --max-time 10 --raw -L "${grafana_url}"      | grep Grafana && \
        curl -s --max-time 10 --raw -L "${alertmanager_url}" | grep Alertmanager && \
        echo "Monitoring URLs are all responding" && \
        return 0
        sleep 10
    done
    echo "ERROR: monitoring URLs did not all respond within ${limit}s (set MONITORING_POLL_TIMEOUT to wait longer)." >&2
    echo "       Check: kubectl -n monitoring get pods; kubectl get ingress -A" >&2
    exit 1
}


get_opts "${@}"

refuse_published_password

# Install deps
install_dependencies

# Install Prom
setup_prom_monitoring

# The GPU Operator brings a DCGM exporter of its own; the device plugin alone
# (roles/nvidia-k8s-gpu-device-plugin, whose names these are) brings none.
if [ -n "$(helm list --short --namespace "$(role_default nvidia-k8s-gpu-device-plugin k8s_gpu_plugin_namespace)" \
    --filter "^$(role_default nvidia-k8s-gpu-device-plugin k8s_gpu_plugin_release_name)\$")" ]; then
    setup_gpu_monitoring
fi

# Install custom gpu dashboards
setup_gpu_monitoring_dashboard

# Print URL outputs
print_monitoring
