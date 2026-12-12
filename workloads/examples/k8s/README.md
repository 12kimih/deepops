# Kubernetes examples

Small workloads that show a cluster runs GPU pods. They are checks, not benchmarks.
`scripts/validation/validate_k8s.py --json --cuda-smoke` is the full check after a deploy.

| File | What it runs |
|---|---|
| [`cluster-gpu-test-job.yml`](cluster-gpu-test-job.yml) | `nvidia-smi` on every GPU of the cluster; `scripts/k8s/verify_gpu.sh` sets the count and runs it |
| [`gpu-test-job.yml`](gpu-test-job.yml) | A pod that holds one GPU, to open a shell in |
| [`nbody.yml`](nbody.yml) | The CUDA n-body sample |
| [`pytorch-job.yml`](pytorch-job.yml) | PyTorch reporting the GPU it sees |
| [`gpu-requests/`](gpu-requests/README.md) | Asking for a GPU by model, memory or MIG profile |
| [`roce/`](roce/) | A multi-node job over RoCE ([guide](../../../docs/k8s-cluster/roce-perf-k8s.md)) |
| [`ingress-loadbalancer.yml`](ingress-loadbalancer.yml), [`ingress-nodeport.yml`](ingress-nodeport.yml) | Values for the ingress controller ([guide](../../../docs/k8s-cluster/ingress.md)) |

## Run one

From this directory:

```bash
kubectl create -f pytorch-job.yml
kubectl wait --timeout=600s --for=condition=Complete job/pytorch-job
kubectl logs job/pytorch-job
kubectl delete -f pytorch-job.yml
```

The log ends with `cuda_available= True` and `device_count= 1`.

```bash
kubectl create -f nbody.yml
kubectl wait --timeout=600s --for=condition=Ready -l app=cuda-nbody pod
kubectl logs -f -l app=cuda-nbody
kubectl delete -f nbody.yml
```

The images come from the [NGC catalog](https://catalog.ngc.nvidia.com/), which lists
current tags and the examples each image holds.
