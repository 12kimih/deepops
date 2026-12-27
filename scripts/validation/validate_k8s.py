#!/usr/bin/env python3
"""Validate a DeepOps Kubernetes GPU deployment with a machine-readable verdict.

Run this anywhere ``kubectl`` can reach the cluster after deploying
``playbooks/k8s-cluster.yml``. It checks node readiness, allocatable
``nvidia.com/gpu`` resources, GPU stack pod health, and can optionally run a
CUDA smoke pod that requests one GPU, and push an image to the cluster's registry
and pull it back.

The default output is one human-readable line per check. With ``--json`` the
script prints a JSON object with stable field names so automation and AI
agents can consume the result directly. ``not_judged`` names what no check
looked at: on a cluster without a GPU, ``ok`` says nothing of the GPU stack's
work.

Exit codes: 0 = all checks passed, 1 = one or more checks failed,
2 = usage or environment error (kubectl not found).
"""

import argparse
import functools
import hashlib
import json
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# The validators start processes the cluster tools' one way (cluster_tools.proc).
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import proc  # noqa: E402

from role_defaults import role_default

SMOKE_NAMESPACE = "deepops-validate"
SMOKE_POD = "deepops-validate-cuda"


# (rc, stdout, stderr), never raising; bounded (cluster_tools.proc).
run = functools.partial(proc.outcome, timeout=60)


def parse_gpu_count(value):
    """Return a non-negative integer GPU count, or zero if malformed."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return 0
    try:
        count = int(value)
    except (ValueError, OverflowError):
        return 0
    return count if count >= 0 else 0


def summarize_nodes(nodes_json):
    """Summarize a ``kubectl get nodes -o json`` document.

    Returns (nodes_total, nodes_ready, gpus_allocatable, nodes), where nodes
    is a stable name-sorted list of per-node details.
    """
    total = ready = gpus = 0
    nodes = []
    for item in nodes_json.get("items", []):
        total += 1
        node_ready = False
        for cond in item.get("status", {}).get("conditions", []):
            if cond.get("type") == "Ready" and cond.get("status") == "True":
                ready += 1
                node_ready = True
                break
        alloc = item.get("status", {}).get("allocatable", {})
        # A malformed allocatable value counts as zero GPUs; the aggregate
        # gpus_allocatable check will then fail loudly for this cluster.
        node_gpus = parse_gpu_count(alloc.get("nvidia.com/gpu", "0"))
        gpus += node_gpus
        nodes.append(
            {
                "name": item.get("metadata", {}).get("name", ""),
                "ready": node_ready,
                "gpus_allocatable": node_gpus,
            }
        )
    nodes.sort(key=lambda node: node["name"])
    return total, ready, gpus, nodes


def summarize_gpu_pods(pods_json):
    """Summarize GPU stack pods. Returns (pods_total, pods_ready)."""
    total = ready = 0
    for item in pods_json.get("items", []):
        total += 1
        phase = item.get("status", {}).get("phase", "")
        if phase == "Succeeded":
            ready += 1
            continue
        if phase != "Running":
            continue
        statuses = item.get("status", {}).get("containerStatuses", [])
        if statuses and all(s.get("ready") for s in statuses):
            ready += 1
    return total, ready


def smoke_pod_manifest(image):
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": SMOKE_POD, "namespace": SMOKE_NAMESPACE},
        "spec": {
            "restartPolicy": "Never",
            "containers": [
                {
                    "name": "cuda-smoke",
                    "image": image,
                    "command": ["nvidia-smi", "-L"],
                    "resources": {"limits": {"nvidia.com/gpu": 1}},
                }
            ],
        },
    }


def run_cuda_smoke(result, image, timeout):
    result["cuda_smoke_ran"] = True
    run(["kubectl", "delete", "namespace", SMOKE_NAMESPACE, "--ignore-not-found"], timeout=120)
    rc, _, err = run(["kubectl", "create", "namespace", SMOKE_NAMESPACE])
    if rc != 0:
        result["failures"].append("could not create smoke namespace: %s" % err)
        return
    rc, _, err = run(
        ["kubectl", "apply", "-f", "-"],
        input=json.dumps(smoke_pod_manifest(image)),
    )
    if rc != 0:
        result["failures"].append("could not create smoke pod: %s" % err)
        return
    deadline = time.time() + timeout
    phase = ""
    while time.time() < deadline:
        rc, phase, _ = run(
            ["kubectl", "-n", SMOKE_NAMESPACE, "get", "pod", SMOKE_POD, "-o", "jsonpath={.status.phase}"]
        )
        if phase in ("Succeeded", "Failed"):
            break
        time.sleep(5)
    rc, logs, _ = run(["kubectl", "-n", SMOKE_NAMESPACE, "logs", SMOKE_POD])
    if phase == "Succeeded" and rc == 0 and "GPU" in logs:
        result["cuda_smoke_ok"] = True
        result["cuda_smoke_gpus"] = sum(1 for line in logs.splitlines() if line.startswith("GPU "))
        run(["kubectl", "delete", "namespace", SMOKE_NAMESPACE, "--ignore-not-found"], timeout=120)
    else:
        result["failures"].append(
            "CUDA smoke pod did not succeed (phase=%s); namespace %s kept for debugging"
            % (phase or "unknown", SMOKE_NAMESPACE)
        )


OCI = "application/vnd.oci.image.%s.v1+json"
REGISTRY_IMAGE = "deepops-validate/push"


def registry_round(registry, timeout=30):
    """Push an image to REGISTRY (HOST:PORT, plain HTTP), pull it back, delete it. The first
    step that did not go right, in words; "" when all did."""
    base = "http://%s" % registry
    # The cluster's own address: a proxy for the way out is no way to it.
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def ask(method, url, data=None, headers=None):
        request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        with direct.open(request, timeout=timeout) as answer:
            return answer.headers, answer.read()

    def described(kind, data):
        return {"mediaType": kind, "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)}

    layer = ("deepops-validate %s" % time.time()).encode()
    config = json.dumps(
        {"architecture": "amd64", "os": "linux", "rootfs": {"type": "layers", "diff_ids": []}}
    ).encode()
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": OCI % "manifest",
            "config": described(OCI % "config", config),
            "layers": [described("application/octet-stream", layer)],
        }
    ).encode()
    step = "reach it"
    try:
        ask("GET", base + "/v2/")
        step = "push a layer"
        for blob in (config, layer):
            where, _ = ask("POST", "%s/v2/%s/blobs/uploads/" % (base, REGISTRY_IMAGE), data=b"")
            place = urllib.parse.urljoin(base, where["Location"])
            place += ("&" if "?" in place else "?") + "digest=" + described("", blob)["digest"]
            ask("PUT", place, data=blob, headers={"Content-Type": "application/octet-stream"})
        step = "push the image"
        tag = "%s/v2/%s/manifests/latest" % (base, REGISTRY_IMAGE)
        ask("PUT", tag, data=manifest, headers={"Content-Type": OCI % "manifest"})
        step = "pull the image back"
        _, pulled = ask("GET", tag, headers={"Accept": OCI % "manifest"})
        digest = json.loads(pulled)["layers"][0]["digest"]
        _, back = ask("GET", "%s/v2/%s/blobs/%s" % (base, REGISTRY_IMAGE, digest))
        if pulled != manifest or back != layer:
            return "what came back is not what was pushed"
        step = "delete the image"
        ask("DELETE", tag.replace("latest", described("", manifest)["digest"]))
    except urllib.error.HTTPError as refused:  # an answer too: read or not, it is closed
        with refused:
            return "could not %s: %s" % (step, refused)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
        return "could not %s: %s" % (step, error)
    return ""


def not_judged(result):
    """What this run says nothing of, each in words."""
    if not result["api_reachable"]:
        return ["everything behind the API, which did not answer"]
    left = []
    if result["gpus_allocatable"] == 0:
        left.append(
            "the GPU stack's work (driver, device plugin, feature discovery, MIG, GPU metrics, sharing): "
            "no node offers a GPU, so its pods running says only that they are installed"
        )
    if not result["cuda_smoke_ran"]:
        left.append("whether a pod runs CUDA on a GPU: no smoke pod ran (--cuda-smoke)")
    if not result["registry_ran"]:
        left.append("the cluster's registry, where it has one: nothing was pushed (--registry)")
    return left


def main():
    parser = argparse.ArgumentParser(description="Validate a DeepOps Kubernetes GPU deployment.")
    parser.add_argument("--json", action="store_true", help="emit one JSON object")
    parser.add_argument(
        "--cuda-smoke",
        action="store_true",
        help="run a CUDA pod requesting one GPU (creates and deletes namespace %s)" % SMOKE_NAMESPACE,
    )
    parser.add_argument(
        "--cuda-image",
        default=role_default("deploy_defaults", "ngc_ready_cuda_container"),
        help="image for the CUDA smoke pod (default: ngc_ready_cuda_container)",
    )
    parser.add_argument(
        "--smoke-timeout",
        type=int,
        default=600,
        help="seconds to wait for the CUDA smoke pod (default: 600)",
    )
    parser.add_argument(
        "--allow-no-gpus",
        action="store_true",
        help="do not fail when the cluster has no allocatable GPUs",
    )
    parser.add_argument(
        "--registry",
        metavar="HOST:PORT",
        help="push a small image to the cluster's registry, pull it back and delete it "
        "(playbooks/k8s-cluster/container-registry.yml: a node's name and 31500)",
    )
    args = parser.parse_args()

    if not shutil.which("kubectl"):
        print("error: kubectl not found in PATH", file=sys.stderr)
        return 2

    result = {
        "ok": False,
        "api_reachable": False,
        "nodes_total": 0,
        "nodes_ready": 0,
        "nodes": [],
        "gpus_allocatable": 0,
        "gpu_stack_pods_total": 0,
        "gpu_stack_pods_ready": 0,
        "cuda_smoke_ran": False,
        "cuda_smoke_ok": False,
        "cuda_smoke_gpus": 0,
        "registry_ran": False,
        "registry_ok": False,
        "not_judged": [],
        "failures": [],
    }

    rc, out, err = run(["kubectl", "get", "nodes", "-o", "json"], timeout=120)
    if rc != 0:
        result["failures"].append("kubectl get nodes failed: %s" % (err or "rc=%s" % rc))
    else:
        result["api_reachable"] = True
        try:
            total, ready, gpus, nodes = summarize_nodes(json.loads(out))
        except json.JSONDecodeError:
            result["failures"].append("could not parse kubectl node output")
            total = ready = gpus = 0
            nodes = []
        result["nodes_total"] = total
        result["nodes_ready"] = ready
        result["nodes"] = nodes
        result["gpus_allocatable"] = gpus
        if total == 0:
            result["failures"].append("cluster reports zero nodes")
        elif ready < total:
            result["failures"].append("%d of %d nodes are not Ready" % (total - ready, total))
        if gpus == 0 and not args.allow_no_gpus:
            result["failures"].append(
                "no allocatable nvidia.com/gpu resources; check GPU Operator or device plugin"
            )

    if result["api_reachable"]:
        rc, out, err = run(
            [
                "kubectl",
                "get",
                "pods",
                "--all-namespaces",
                "-l",
                "app.kubernetes.io/managed-by in (gpu-operator)",
                "-o",
                "json",
            ],
            timeout=120,
        )
        # Zero GPU Operator pods is a valid answer (a cluster on the device plugin
        # alone); a read that failed or could not be parsed is not, and fails.
        pods_total = pods_ready = 0
        if rc != 0:
            result["failures"].append("kubectl get pods (GPU stack) failed: %s" % (err or "rc=%s" % rc))
        else:
            try:
                pods_total, pods_ready = summarize_gpu_pods(json.loads(out))
            except json.JSONDecodeError:
                result["failures"].append("could not parse kubectl pod output for the GPU stack")
        result["gpu_stack_pods_total"] = pods_total
        result["gpu_stack_pods_ready"] = pods_ready
        if pods_total and pods_ready < pods_total:
            result["failures"].append(
                "%d of %d GPU stack pods are not ready" % (pods_total - pods_ready, pods_total)
            )

    if args.cuda_smoke and result["api_reachable"]:
        if result["gpus_allocatable"] > 0:
            run_cuda_smoke(result, args.cuda_image, args.smoke_timeout)
        elif args.allow_no_gpus:  # else said above
            result["failures"].append("no allocatable GPU, so the CUDA smoke pod asked for did not run")

    if args.registry:
        wrong = registry_round(args.registry)
        result["registry_ran"], result["registry_ok"] = True, not wrong
        if wrong:
            result["failures"].append("registry %s: %s" % (args.registry, wrong))

    result["not_judged"] = not_judged(result)
    result["ok"] = not result["failures"]

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for key in (
            "api_reachable",
            "nodes_total",
            "nodes_ready",
            "gpus_allocatable",
            "gpu_stack_pods_total",
            "gpu_stack_pods_ready",
            "cuda_smoke_ran",
            "cuda_smoke_ok",
            "cuda_smoke_gpus",
            "registry_ran",
            "registry_ok",
        ):
            print("%s=%s" % (key, result[key]))
        for left in result["not_judged"]:
            print("not judged: %s" % left)
        for failure in result["failures"]:
            print("FAIL: %s" % failure)
        print("ok=%s" % result["ok"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
