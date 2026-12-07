#!/usr/bin/env bash
# {{ ansible_managed }}
# roles/nvidia_hpc_sdk: the HPC SDK compilers in every shell

export NVARCH="$(uname -s)_$(uname -m)"
export NVCOMPILERS="{{ hpcsdk_install_dir }}"
export MANPATH="${MANPATH:+$MANPATH:}${NVCOMPILERS}/${NVARCH}/{{ hpcsdk_version_dir }}/compilers/man"
export PATH="${NVCOMPILERS}/${NVARCH}/{{ hpcsdk_version_dir }}/compilers/bin:${PATH}"
