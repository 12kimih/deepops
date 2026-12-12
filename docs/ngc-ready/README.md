# NGC Ready Server Deployment Guide

NVIDIA GPU Cloud (NGC) containers leverage the power of NGC-Ready servers with NVIDIA GPUs. This document describes how to set up your NGC-Ready server with a software stack optimized to run NGC containers.

- [NGC Ready Server Deployment Guide](#ngc-ready-server-deployment-guide)
  - [Prerequisites](#prerequisites)
  - [Setup](#setup)
  - [Installation](#installation)
  - [Testing](#testing)

## Prerequisites

These instructions assume the following:

- You have a NGC-Ready server. To determine if your server is NGC-Ready, please review the list of validated servers at the NGC-Ready Server documentation page - https://docs.nvidia.com/certification-programs/ngc-ready-systems/index.html
- Your NGC-Ready Server has a compatible Linux distribution installed:
  one of DeepOps' [platforms](../deepops/platforms.md)

## Setup

NGC-Ready Server setup can be done from the NGC-Ready server itself or a 'control' machine such as a laptop with SSH access to the NGC-Ready Server.

```bash
# Clone code repo and install pre-requisite software
git clone https://github.com/12kimih/deepops.git
cd deepops
./scripts/setup.sh
```

## Installation

This process installs the pinned NVIDIA driver branch (`nvidia_driver_branch`), Docker, the NVIDIA Container Toolkit and DCGM.

```bash
# Install NGC-Ready software stack
# where:
#   <ssh-user>: SSH username to reach NGC-Ready server
#   <ip-of-host>: IP of NGC-Ready server, or localhost. The trailing comma is required
# If SSH requires a password, add: -k
# If sudo requires a password, add: -K
ansible-playbook -u <ssh-user> -i <ip-of-host>, playbooks/ngc-ready-server.yml
```

## Testing

This process will test the functionality of the NGC-Ready server by running a functional test and two deep learning framework container tests from the NVIDIA Container Registry.

```bash
# Run NGC-Ready tests
# where:
#   <ssh-user>: SSH username to reach NGC-Ready server
#   <ip-of-host>: IP of NGC-Ready server, or localhost. The trailing comma is required
# If SSH requires a password, add: -k
# If sudo requires a password, add: -K
ansible-playbook -u <ssh-user> -i <ip-of-host>, playbooks/ngc-ready-server.yml --tags test
```
