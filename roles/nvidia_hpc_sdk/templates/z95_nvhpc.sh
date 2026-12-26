#!/usr/bin/env bash
# {{ ansible_managed }}
# roles/nvidia_hpc_sdk: the HPC SDK compilers in every shell

export NVARCH="$(uname -s)_$(uname -m)"
export NVCOMPILERS="{{ hpcsdk_install_dir }}"
# With nothing before it the colon stays: a MANPATH that starts with one means the system's
# pages too (manpath(1)), and one without hides them all.
export MANPATH="${MANPATH-}:${NVCOMPILERS}/${NVARCH}/{{ hpcsdk_version_dir }}/compilers/man"
export PATH="${NVCOMPILERS}/${NVARCH}/{{ hpcsdk_version_dir }}/compilers/bin:${PATH}"
