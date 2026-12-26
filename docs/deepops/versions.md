# Component versions

Every version, container image and chart that a DeepOps role pins by default,
generated from `roles/*/defaults/main.yml` by `scripts/docs/generate.py`. The
last column shows where `config.example/` sets a different value. To change a
version, override the variable in your `config/group_vars`; to change the
default, edit the role's defaults and run `scripts/docs/generate.py`.

`scripts/deepops/upstream.py` lists every pin whose upstream has a newer release
(`--check` fails on one). The line above each version pin names where its releases are
published (`# upstream: git|pypi|helm|deb|oci|cuda <source>`, or `manual`/`hold` with
the reason), so a new pin is tracked from the start; container images are compared with
their registry's tags (`scripts/deepops/image_pins.py pin IMAGE:TAG` prints the line to
pin). Each component's update steps are in [update-deepops.md](update-deepops.md).

What a role installs from a distribution moves with the platform's updates and has no
pin. `upstream.py --distro` adds a row for each such package whose conformance record
names it per platform and its project's releases (`packages:` and `upstream:`, the same
source grammar): its newest version in the platform's archives (every pocket a host takes
updates from, EPEL included) beside the project's newest release, `lags` where the
distribution is behind. The rows are for reading, never a failure: a package leaves the
distribution only by the policy in [conformance.md](conformance.md).

<!-- BEGIN GENERATED: versions -->
| Role | Variable | Default | config.example |
|---|---|---|---|
| alertmanager | `alertmanager_container` | `prom/alertmanager:v0.35.1@sha256:4e3d029e69c7` |  |
| cluster_bot | `cluster_bot_slack_bolt_version` | `1.31.2` |  |
| cluster_bot | `cluster_bot_slack_sdk_version` | `3.53.0` |  |
| cluster_bot | `cluster_bot_ruamel_yaml_version` | `0.19.1` |  |
| deploy_defaults | `ngc_ready_cuda_container` | `nvcr.io/nvidia/cuda:13.5.1-base-ubuntu24.04@sha256:57861610a87f` |  |
| deploy_defaults | `ngc_ready_pytorch_container` | `nvcr.io/nvidia/pytorch:26.12-py3@sha256:1dc52879a6dc` |  |
| deploy_defaults | `nccl_tests_version` | `2.22.0` |  |
| deploy_defaults | `ngc_ready_tensorflow_container` | `nvcr.io/nvidia/tensorflow:25.02-tf2-py3@sha256:c83b37d26f19` |  |
| deploy_defaults | `validation_python_container` | `python:3.15-slim@sha256:65a65fc7b30b` |  |
| deploy_defaults | `validation_small_container` | `alpine:3.25@sha256:694479177966` |  |
| docker | `docker_engine_version` | `29.10.2` |  |
| easy-build | `easybuild_version` | `5.4.2` |  |
| easy-build | `easybuild_setuptools_version` | `82.0.1` |  |
| enroot | `enroot_version` | `4.2.1` |  |
| fail2ban | `fail2ban_version` | `1.1.1` |  |
| grafana | `grafana_container` | `grafana/grafana:13.4.1@sha256:5733544633c2` |  |
| grafana | `grafana_logs_plugin_version` | `0.36.1` |  |
| k8s-internal-container-registry | `container_registry_version` | `2.1.0` |  |
| lmod | `lmod_version` | `9.5.1` |  |
| log_search | `log_search_container` | `victoriametrics/victoria-logs:v1.57.0@sha256:371f181146fc` |  |
| mariadb | `mariadb_branch` | `12.3` |  |
| miniforge | `miniforge_version` | `26.11.0-0` |  |
| mofed | `mofed_doca_version` | `3.2.3` |  |
| netapp-trident | `trident_version` | `26.10.2` |  |
| netapp-trident | `trident_helm_chart_version` | `100.2610.2` |  |
| nfs-client-provisioner | `k8s_nfs_client_chart_version` | `4.0.18` |  |
| nginx | `nginx_branch` | `1.30` |  |
| nginx-docker-registry-cache | `nginx_docker_cache_image` | `rpardini/docker-registry-proxy:0.8.0@sha256:fe958e7a4b7e` |  |
| nhc | `nhc_version` | `1.5.1` |  |
| nvidia-dcgm-exporter | `dcgm_exporter_container` | `nvcr.io/nvidia/k8s/dcgm-exporter:4.7.0-4.9.0-distroless@sha256:2490e1dfb5ba` |  |
| nvidia-dgx-firmware | `firmware_update_tag` | `21.11.2` |  |
| nvidia-dgx-firmware | `firmware_update_container` | `nvfw-dgxa100_21.11.2_211102.tar.gz` |  |
| nvidia-gpu-operator | `gpu_operator_chart_version` | `v26.7.3` |  |
| nvidia-gpu-operator | `gpu_operator_driver_version` | `620.70.10` |  |
| nvidia-k8s-gpu-device-plugin | `k8s_gpu_plugin_chart_version` | `0.20.2` |  |
| nvidia-k8s-gpu-feature-discovery | `k8s_gpu_feature_discovery_chart_version` | `0.20.2` |  |
| nvidia-mig-manager | `mig_manager_version` | `0.15.2` |  |
| nvidia-network-operator | `nvidia_network_operator_version` | `26.10.1` |  |
| nvidia-network-operator | `nvidia_network_operator_mpi_operator_version` | `v0.8.2` |  |
| nvidia_container_toolkit | `nvidia_container_toolkit_version` | `1.20.3-1` |  |
| nvidia_hpc_sdk | `hpcsdk_major_version` | `26` |  |
| nvidia_hpc_sdk | `hpcsdk_minor_version` | `9` |  |
| nvidia_versions | `nvidia_driver_branch` | `620` |  |
| nvidia_versions | `nvidia_driver_pre_turing_max_branch` | `580` |  |
| nvidia_versions | `nvidia_driver_open_only_min_branch` | `615` |  |
| nvidia_versions | `nvidia_dgx_driver_branch` | `580` |  |
| openmpi | `openmpi_version` | `5.0.11` |  |
| prometheus | `prometheus_container` | `prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d` |  |
| prometheus-ipmi-exporter | `ipmi_exporter_container` | `quay.io/prometheuscommunity/ipmi-exporter:v1.11.1@sha256:624f09a5ce55` |  |
| prometheus-node-exporter | `node_exporter_container` | `quay.io/prometheus/node-exporter:v1.13.1@sha256:011e2d12c5bf` |  |
| prometheus-slurm-exporter | `slurm_exporter_container` | `deepops/prometheus-slurm-exporter:2.0.0` |  |
| runai | `runai_kai_chart_version` | `v0.18.11` |  |
| runai | `runai_gpu_operator_min_version` | `v26.7.1` |  |
| runai | `runai_chart_version` | `3.0.33` |  |
| runai | `runai_platform_ingress_chart_version` | `1.58.3` |  |
| runai | `runai_gateway_api_version` | `v1.4.0` |  |
| runai | `runai_gateway_controller_version` | `v2.2.9` |  |
| runai | `runai_platform_prometheus_min_version` | `88.6.5` |  |
| slurm | `slurm_version` | `26.11.1` |  |
| slurm | `slurm_pyxis_version` | `0.24.0` |  |
| standalone-container-registry | `standalone_container_registry_image` | `registry:3.1.5@sha256:4462e9291b96` |  |
| storage_scale_client | `storage_scale_client_version` | `5.2.3-6.5` |  |
| storage_scale_client | `storage_scale_client_gskit_version` | `8.0.55-19.1` |  |
| thanos | `thanos_container` | `quay.io/thanos/thanos:v0.42.5@sha256:0a546b98a8dd` |  |
| tigervnc | `tigervnc_version` | `1.16.2` |  |
| warewulf | `warewulf_version` | `4.7.3` |  |
| examples/model-cache | `huggingface_hub` | `2.1.1` | |
| examples/vllm | `vllm` | `0.32.0` | |
<!-- END GENERATED: versions -->
