# Docker Login

Many of the workloads enabled by DeepOps rely on container images distributed through registries such as [Docker Hub](https://hub.docker.com) or [NVIDIA NGC](https://ngc.nvidia.com).
While many of these container images can be downloaded without logging in, logging in may be required to access some images.
On Docker Hub, logging in also enables [higher rate limits](https://www.docker.com/increase-rate-limits) for container pulls.

- [Docker Login](#docker-login)
  - [Kubernetes pods using private registries](#kubernetes-pods-using-private-registries)
  - [Slurm jobs using private registries](#slurm-jobs-using-private-registries)
    - [Singularity](#singularity)
    - [Enroot](#enroot)
  - [System containers using private registries](#system-containers-using-private-registries)

## Kubernetes pods using private registries

To use container images from private registries for Kubernetes pods, you will need to create a Kubernetes Secret which contains the relevant credentials.
The easiest method is to provide the credentials directly on the command line:

```bash
kubectl create secret docker-registry regcred \
  --docker-server=<your-registry-server> \
  --docker-username=<your-name> \
  --docker-password=<your-pword> \
  --docker-email=<your-email>
```

Then, when creating a pod, you will need to specify this secret in the `imagePullSecrets` section of your container spec:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: private-reg
spec:
  containers:
    - name: private-reg-container
      image: <your-private-image>
  imagePullSecrets:
    - name: regcred
```

The [Kubernetes documentation](https://kubernetes.io/docs/tasks/configure-pod-container/pull-image-private-registry/) has more detail on setting this up.

## Slurm jobs using private registries

The process for using private registries depends on your container runtime. Enroot/Pyxis is the runtime DeepOps installs and validates for Slurm; the Singularity/Apptainer notes below apply only if your site provides that runtime separately.

### Singularity

DeepOps no longer installs Singularity (the wrapper role is retired; Singularity lives on upstream as [Apptainer](https://apptainer.org/), and Enroot/Pyxis is the supported Slurm runtime). If your site provides Apptainer/Singularity, it gets container pull credentials using environment variables:

```bash
export SINGULARITY_DOCKER_USERNAME=<username>
export SINGULARITY_DOCKER_PASSWORD=<password>
```

Note that because Singularity downloads the container image to a file in your local directory, you can typically pull the container before running your Slurm job, and then make use of the downloaded file in your job.

The [Singularity documentation](https://sylabs.io/guides/3.5/user-guide/singularity_and_docker.html#making-use-of-private-images-from-docker-hub) has more detail on how to use private images.

### Enroot

[Enroot](https://github.com/NVIDIA/enroot) uses credentials configured through `$ENROOT_CONFIG_PATH/.credentials`.
In most Slurm installations, `ENROOT_CONFIG_PATH` will be `$HOME/.config/enroot`.
Because Enroot pulls containers on the fly as Slurm jobs start, the credentials file needs to be accessible in a shared filesystem which all nodes can access at job start.

The file is in netrc format, one line per host, and enroot reads two hosts from it for
a registry whose tokens come from another host: it takes the user from the line of the
registry it pulls from, and hands the file to curl for the token request, which goes to
the authentication host the registry names and uses that host's line
(`/usr/lib/enroot/docker.sh`, enroot 4.2.1). With only one of the two lines the pull is
anonymous: public images still come, private ones are refused (401).

```bash
# NVIDIA GPU Cloud: both lines (enroot's import documentation). The login is literally $oauthtoken.
machine nvcr.io login $oauthtoken password <NGC API key>
machine authn.nvidia.com login $oauthtoken password <NGC API key>

# Docker Hub: the registry, and the host its tokens come from.
machine registry-1.docker.io login <username> password <access token>
machine auth.docker.io login <username> password <access token>

# A registry that issues its own tokens: its one line.
machine <registry host> login <username> password <token>
```

Keep the file readable by you alone (`chmod 600`). enroot's own example for Docker Hub
shows only the `registry-1.docker.io` line; by the code above the token request then
carries no password, so the `auth.docker.io` line is needed too (read from the source,
not tried against a private image). See the
[Enroot documentation](https://github.com/NVIDIA/enroot/blob/v4.2.1/doc/cmd/import.md).

## System containers using private registries

DeepOps performs some container pulls as part of setting up a cluster, so many deployments will want to enable a registry login for the root user during the setup process. To enable this, we provide a convenience playbook [docker-login.yml](../../playbooks/container/docker-login.yml) that you can use to log into one or more registries on each node in a cluster.

**_Note that we recommend registering a separate service account on the container registries for system setup, rather than relying on the individual account of an individual person._**

First, create an Ansible vars file to store your registry login information.
You can put this directly in your DeepOps [config directory](../../config.example), but for security, we recommend creating a separate [Ansible Vault](https://docs.ansible.com/ansible/2.8/user_guide/vault.html) file.

```bash
ansible-vault create config/docker-login.yml
New Vault password:
Confirm New Vault password:
```

This will open your editor of choice, where you can enter the login information in a `docker_login_registries` variable.
An example appears below, or in the [defaults for the docker-login role](../../roles/docker-login/defaults/main.yml):

```yaml
docker_login_registries:
  - registry: nvcr.io
    username: "$oauthtoken"
    password: "<api-token>"
  - registry: docker.io
    username: "my-docker-username"
    password: "my-docker-password"
```

Once you have created the Vault file, you can run the `docker-login.yml` playbook, entering the password during the playbook run:

```bash
ansible-playbook -e @config/docker-login.yml --ask-vault-pass playbooks/container/docker-login.yml
Vault password:

PLAY [all] **************************************************

...
```

Once the playbook runs, subsequent docker pulls from the registries you specify will use the credentials you used to log in.
This will enable the root user to pull containers which may require logging in, e.g.

```bash
docker pull nvcr.io/nvidia/hpc-benchmarks:20.10-hpl
20.10-hpl: Pulling from nvidia/hpc-benchmarks
f52357ed8777: Pull complete
...
```

**_Note that only the root user will use these credentials. Other users of the cluster should provide their own docker logins to use private containers._**

To stop using a registry, remove it from `docker_login_registries` and run the playbook again: the role records the registries it logged into and logs out of one no longer listed, so its credential leaves root's Docker configuration. `docker_login_state: absent` logs out of all of them.
