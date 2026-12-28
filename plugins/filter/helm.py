"""Which workloads a Helm release runs, and which of them still lack pods (pure functions)."""

import json

import yaml

KINDS = ("DaemonSet", "Deployment", "StatefulSet")


def helm_workloads(manifest):
    """The workloads of MANIFEST (helm get manifest), each only as kubectl get needs it."""
    return [
        {
            "apiVersion": doc["apiVersion"],
            "kind": doc["kind"],
            "metadata": {k: v for k, v in doc["metadata"].items() if k in ("name", "namespace")},
        }
        for doc in yaml.safe_load_all(manifest or "")
        if isinstance(doc, dict) and doc.get("kind") in KINDS
    ]


def _ready(item):
    spec, status = item.get("spec") or {}, item.get("status") or {}
    if status.get("observedGeneration", 0) < item["metadata"].get("generation", 0):
        return False  # its controller has not seen what was just applied
    if item["kind"] == "DaemonSet":
        # One updated only as its pods are deleted has no rollout to follow.
        if (spec.get("updateStrategy") or {}).get("type") == "OnDelete":
            return True
        wanted, updated = status.get("desiredNumberScheduled", 0), status.get("updatedNumberScheduled", 0)
        have = status.get("numberAvailable", 0)
    else:
        wanted, updated = spec.get("replicas", 1), status.get("updatedReplicas", 0)
        have = status.get("availableReplicas", 0)
        if (spec.get("updateStrategy") or {}).get("type") == "OnDelete":
            return True
    return min(updated, have) >= wanted


def helm_unready(answer):
    """[{name: kind/name, namespace}] of the workloads in ANSWER (kubectl get -o json, a
    List or the one object) that lack pods."""
    found = json.loads(answer) if (answer or "").strip() else {}
    items = found.get("items", [found] if found else [])
    return [
        {"name": f"{i['kind'].lower()}/{i['metadata']['name']}", "namespace": i["metadata"]["namespace"]}
        for i in items
        if not _ready(i)
    ]


class FilterModule:
    def filters(self):
        return {"helm_workloads": helm_workloads, "helm_unready": helm_unready}
